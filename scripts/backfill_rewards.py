"""Fill session_rewards from the #dan-session-logs history, with rosters from scrollcase session pages.

Prints what it would write. Nothing is written without --apply, and posts already saved are skipped.

    uv run python scripts/backfill_rewards.py --env PATH --pages DIR [--fetch] [--apply [--create-tables]]

The private inputs live in backfill_data/ (gitignored, because this repo is public):
  channel.json      the channel history; --fetch downloads it again with the bot's token (read only)
  corrections.json  {"dm_user_id", "players": {page name: Discord id or null}, "posts": {message id: {...}}}
                    A post's entry may set skip, date, adventure, gold, streaming, downtime, note,
                    recipients (ids), replaced_by (message id), or force (not recognised as a rewards post).
"""
import argparse
import json
import re
import sys
import time
from datetime import datetime
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from utils.rewards import (  # noqa: E402
    EASTERN,
    adventure_code,
    game_night,
    parse_downtime,
    parse_gold_and_items,
    parse_streaming,
)

CHANNEL_ID = 1324201074382344213
GUILD_MESSAGE_URL = "https://discord.com/channels/{guild}/{channel}/{message}"
DATA = Path(__file__).resolve().parent.parent / "backfill_data"

_PREFIX = re.compile(r"^(?:today's adventure )?rewards:\s*", re.I)
_REWARDS_START = re.compile(
    r"[\s:,.]+(?:rewards\b:?|level if\b|gold\s+[\d.]|~?[\d.,]+\s*(?:gp|g|gold|downtime|hours?|streaming)\b|(?<=,\s)~?\d)",
    re.I,
)
_MENTION = re.compile(r"<@!?(\d+)>")


def split_post(content: str) -> tuple[str, str] | None:
    """A rewards post as (adventure, rewards), or None when it isn't one."""
    text = _PREFIX.sub("", _MENTION.sub("", content).strip())
    if text.startswith((">", "`", "!", "/", "(")) or not re.search(r"downtime|streaming", text, re.I):
        return None
    start = _REWARDS_START.search(text)
    if not start or not adventure_code(text[: start.start()] or None):
        return None
    rewards = re.sub(r"^[\s:,.]*(?:rewards\b:?)?\s*", "", text[start.start():], flags=re.I)
    return text[: start.start()].strip(" :,."), rewards.strip()


def parse_page(name: str, text: str) -> dict:
    """The parts of a scrollcase session page used here."""
    front = text.split("---", 2)[1]
    players = [
        {"player": player.strip().strip("\"'"), "character": character.strip().strip("\"'")}
        for player, character in re.findall(r"- player:\s*(.+?)\s*\n\s+character:\s*(.+?)\s*\n", front)
    ]
    section = re.search(r"^## Rewards\s*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    rewards = section.group(1).strip() if section else ""

    def field(label: str) -> Decimal | None:
        match = re.search(rf"\*\*{label}\*\*:\s*([\d,]+(?:\.\d+)?)", rewards)
        return Decimal(match.group(1).replace(",", "")) if match else None

    return {
        "file": name,
        "adventure": re.search(r"^adventure:\s*(.+?)\s*$", front, re.M).group(1),
        "players": players,
        "rewards": rewards,
        "gold": field("Gold"),
        "downtime": field("Downtime"),
        "streaming": field("Streaming hours"),
    }


def build_records(messages, pages, sessions, warhorn, corrections) -> tuple[list[dict], list[str]]:
    """What to write, oldest first, and the differences worth a look.

    ``sessions`` and ``warhorn`` are rows with ``date``, ``name`` and ids; ``pages`` is keyed by ISO date.
    """
    records, notes = [], []
    names = {}
    for name, user_id in corrections["players"].items():
        names.setdefault(user_id, name)  # the first spelling listed is the one shown
    used_pages = set()
    dm = corrections["dm_user_id"]
    for message in messages:
        fix = corrections["posts"].get(message["id"], {})
        content = message["content"]
        parts = split_post(content)
        if fix.get("skip") or not (parts or fix.get("force")):
            continue
        adventure, rewards = parts or (fix["adventure"], content)
        adventure = fix.get("adventure", adventure)
        posted = datetime.fromisoformat(message["timestamp"])
        night = fix.get("date") or game_night(posted).isoformat()
        code = adventure_code(adventure)
        gold, items = parse_gold_and_items(rewards)
        if "gold" in fix:
            gold = None if fix["gold"] is None else Decimal(str(fix["gold"]))
        items = fix.get("items", items)

        def match(rows):
            return next((r for r in rows if r["date"] == night and adventure_code(r["name"]) == code), None)

        replaced = bool(fix.get("replaced_by"))
        session, listed = match(sessions), match(warhorn)
        page = None if replaced else pages.get(night)
        if page:
            used_pages.add(night)
            if adventure_code(page["adventure"]) != code:
                notes.append(f"{night}: page says {page['adventure']}, post says {adventure}")

        tagged = [int(i) for i in _MENTION.findall(content)] + [int(i) for i in fix.get("recipients", [])]
        tagged = [i for i in dict.fromkeys(tagged) if i != dm]
        display = {int(u["id"]): u.get("global_name") or u["username"] for u in message.get("mentions", [])}
        if page:
            recipients = [
                {
                    "discord_user_id": corrections["players"].get(p["player"]),
                    "player_name": p["player"],
                    "character_name": p["character"],
                }
                for p in page["players"]
            ]
            for person in recipients:
                if person["player_name"] not in corrections["players"]:
                    notes.append(f"{night}: no mapping for page player {person['player_name']}")
            on_page = {p["discord_user_id"] for p in recipients}
            if tagged:
                extra = [names.get(i) or display.get(i, str(i)) for i in tagged if i not in on_page]
                absent = [p["player_name"] for p in recipients if p["discord_user_id"] not in tagged]
                if extra:
                    notes.append(f"{night}: tagged on the post, not on the page (left out): {', '.join(extra)}")
                if absent:
                    notes.append(f"{night}: on the page (kept), not tagged on the post: {', '.join(absent)}")
        else:
            recipients = [
                {"discord_user_id": i, "player_name": names.get(i) or display.get(i, str(i))} for i in tagged
            ]

        streaming = Decimal(str(fix["streaming"])) if "streaming" in fix else parse_streaming(content)
        downtime = Decimal(str(fix["downtime"])) if "downtime" in fix else parse_downtime(content)
        if page:
            for label, post_value, page_value in (
                ("gold", gold, page["gold"]), ("downtime", downtime, page["downtime"]),
                ("streaming", streaming, page["streaming"]),
            ):
                # Pages round some amounts down to whole gp.
                if post_value != page_value and not (
                    label == "gold" and None not in (post_value, page_value) and abs(post_value - page_value) < 1
                ):
                    notes.append(f"{night}: {label} is {post_value} on the post (kept), {page_value} on the page")
        warhorn_id = (session or listed or {}).get("warhorn_session_id")
        records.append({
            "message_id": message["id"],
            "replaced_by": fix.get("replaced_by"),
            "reward": {
                "session_id": session["id"] if session else None,
                "warhorn_session_id": warhorn_id,
                "session_date": night,
                "adventure": (session or listed or {"name": adventure})["name"][:255],
                "adventure_code": code,
                "dm_user_id": fix.get("dm_user_id", dm),
                "gold_gp": gold,
                "downtime_days": downtime,
                "streaming_hours": streaming,
                "rewards_text": rewards,
                "posted_text": content,
                "recap_text": page["rewards"] if page else None,
                "recap_ref": page["file"] if page else None,
                "recipients_known": bool(recipients) and not fix.get("partial_recipients"),
                "discord_channel_id": CHANNEL_ID,
                "discord_message_id": int(message["id"]),
                "discord_url": GUILD_MESSAGE_URL.format(
                    guild=corrections["guild_id"], channel=CHANNEL_ID, message=message["id"]
                ),
                "source": "backfill",
                "note": fix.get("note"),
            },
            "items": items,
            "recipients": recipients,
        })
    for night in sorted(set(pages) - used_pages):
        notes.append(f"{night}: page with no rewards post")
    nights = {r["reward"]["session_date"] for r in records}
    for row in sessions:
        if row["date"] not in nights:
            notes.append(f"{row['date']}: {row['name']} was logged by /gotime but has no rewards post")
    return records, notes


def print_plan(records: list[dict], notes: list[str]) -> None:
    for record in records:
        r = record["reward"]
        who = ", ".join(
            p["player_name"] + ("" if p["discord_user_id"] else " (no id)") for p in record["recipients"]
        )
        if not r["recipients_known"]:
            who = f"{who} (incomplete)" if who else "unknown"
        link = "gotime" if r["session_id"] else "warhorn" if r["warhorn_session_id"] else "-"
        print(f"{r['session_date']}  {r['adventure']}{'  [REPLACED]' if record['replaced_by'] else ''}")
        print(f"    gold {r['gold_gp']} | downtime {r['downtime_days']} | streaming {r['streaming_hours']} | {link}")
        print(f"    items: {'; '.join(record['items']) or 'none'}")
        print(f"    recipients: {who}")
        if r["note"]:
            print(f"    note: {r['note']}")
    print(f"\n{len(records)} records, {sum(r['reward']['recipients_known'] for r in records)} with recipients")
    for column in ("gold_gp", "downtime_days", "streaming_hours"):
        empty = [r["reward"]["session_date"] for r in records if r["reward"][column] is None]
        print(f"no {column}: {', '.join(empty) or 'none'}")
    print("\nDifferences:")
    for note in notes:
        print(f"  {note}")


def fetch_channel(token: str) -> list[dict]:
    import requests

    messages, before = [], None
    while True:
        response = requests.get(
            f"https://discord.com/api/v10/channels/{CHANNEL_ID}/messages",
            params={"limit": 100, **({"before": before} if before else {})},
            headers={"Authorization": f"Bot {token}"},
            timeout=30,
        )
        if response.status_code == 429:
            time.sleep(float(response.headers.get("Retry-After", 2)) + 0.5)
            continue
        response.raise_for_status()
        page = response.json()
        messages += page
        if len(page) < 100:
            return messages[::-1]
        before = page[-1]["id"]


def read_sessions(db) -> tuple[list[dict], list[dict]]:
    from datetime import timezone

    conn = db._connect()
    try:
        cursor = conn.cursor(dictionary=True)
        result = []
        for table, key in (("sessions", "id, "), ("warhorn_sessions", "")):
            cursor.execute(f"SELECT {key}warhorn_session_id, session_name AS name, session_starts_at FROM {table}")
            rows = cursor.fetchall()
            for row in rows:
                start = row.pop("session_starts_at").replace(tzinfo=timezone.utc)
                row["date"] = start.astimezone(EASTERN).date().isoformat()
            result.append(rows)
        cursor.close()
        return result[0], result[1]
    finally:
        conn.close()


def apply(db, records: list[dict], *, create_tables: bool) -> int:
    """Write in one transaction. Returns how many were added; posts already saved are skipped."""
    conn = db._connect()
    try:
        cursor = conn.cursor(dictionary=True)
        if create_tables:
            db.create_rewards_tables(cursor)
        cursor.execute("SELECT id, discord_message_id FROM session_rewards WHERE discord_message_id IS NOT NULL")
        saved = {str(row["discord_message_id"]): row["id"] for row in cursor.fetchall()}
        added = 0
        new = [r for r in records if r["message_id"] not in saved]
        for record in new:
            saved[record["message_id"]] = db.insert_session_rewards(
                cursor, record["reward"], record["items"], record["recipients"]
            )
            added += 1
        for record in new:
            if record["replaced_by"]:
                cursor.execute(
                    "UPDATE session_rewards SET superseded_by=%s WHERE id=%s",
                    (saved[record["replaced_by"]], saved[record["message_id"]]),
                )
        conn.commit()
        cursor.close()
        return added
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--env", default=".env", help=".env with the database (and, for --fetch, bot token) settings")
    parser.add_argument("--pages", type=Path, required=True, help="scrollcase public/sessions folder")
    parser.add_argument("--fetch", action="store_true", help="download the channel history again")
    parser.add_argument("--apply", action="store_true", help="write to the database")
    parser.add_argument("--create-tables", action="store_true", help="with --apply, create the tables if missing")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    import os

    from dotenv import load_dotenv

    load_dotenv(args.env)
    from utils import db

    channel = DATA / "channel.json"
    if args.fetch:
        channel.write_text(json.dumps(fetch_channel(os.environ["DISCORD_TOKEN"])), encoding="utf-8")
    messages = json.loads(channel.read_text(encoding="utf-8"))
    corrections = json.loads((DATA / "corrections.json").read_text(encoding="utf-8"))
    pages = {p.stem: parse_page(p.name, p.read_text(encoding="utf-8")) for p in sorted(args.pages.glob("????-??-??.md"))}
    sessions, warhorn = read_sessions(db)
    records, notes = build_records(messages, pages, sessions, warhorn, corrections)
    print_plan(records, notes)
    if args.apply:
        print(f"\nAdded {apply(db, records, create_tables=args.create_tables)} records.")
    else:
        print("\nDry run: nothing was written.")


if __name__ == "__main__":
    main()
