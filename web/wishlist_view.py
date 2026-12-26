"""Shape wishlist rows for the web page. No web-framework imports, so it can be unit-tested."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from utils.adventure_catalog import canonical_catalog_name, normalize
from utils.warhorn_api import parse_warhorn_dt
from utils.wishlist_format import build_player_wishlists, build_wishlist_catalog, match_wishlist_adventure

EASTERN = ZoneInfo("America/New_York")


def _player_names(entries: list[dict]) -> dict[int, str]:
    """Newest display name per player, matching ``build_player_wishlists``."""
    return {player["discord_user_id"]: player["display_name"] for player in build_player_wishlists(entries)}


def _last_run_by_adventure(adventures: list[str], recent_sessions: list[dict]) -> dict[str, datetime]:
    catalog = [{"adventure": name} for name in adventures]
    last_run: dict[str, datetime] = {}
    for session in recent_sessions:
        matched = match_wishlist_adventure(catalog, session["name"])
        if not matched:
            continue
        played = parse_warhorn_dt(session["startsAt"]).astimezone(EASTERN)
        if matched not in last_run or played > last_run[matched]:
            last_run[matched] = played
    return last_run


def build_adventure_rows(entries: list[dict], recent_sessions: list[dict], catalog: list[dict]) -> list[dict]:
    """One row per requested adventure, with catalog details and cleanup hints.

    ``suggested_name`` is the catalog spelling when the stored name differs
    from it. ``duplicates`` lists other stored names that resolve to the same
    adventure, so they can be merged.
    """
    names = _player_names(entries)
    by_catalog_name = {entry["name"]: entry for entry in catalog}
    adventures = [item["adventure"] for item in build_wishlist_catalog(entries)]
    last_run = _last_run_by_adventure(adventures, recent_sessions)

    requesters: dict[str, list[dict]] = {}
    first_added: dict[str, datetime] = {}
    for entry in entries:
        adventure = entry["adventure"]
        requesters.setdefault(adventure, []).append({
            "id": entry["discord_user_id"],
            "name": names.get(entry["discord_user_id"]) or f"user {entry['discord_user_id']}",
            "rank": entry.get("top_rank"),
        })
        created = entry.get("created_at")
        if created and (adventure not in first_added or created < first_added[adventure]):
            first_added[adventure] = created

    canonical: dict[str, str | None] = {}
    groups: dict[str, list[str]] = {}
    for adventure in adventures:
        canonical[adventure] = adventure if adventure in by_catalog_name else canonical_catalog_name(adventure, catalog)
        key = normalize(canonical[adventure] or adventure) or adventure.casefold()
        groups.setdefault(key, []).append(adventure)

    rows = []
    for adventure in adventures:
        catalog_name = canonical[adventure]
        info = by_catalog_name.get(catalog_name) if catalog_name else None
        key = normalize(catalog_name or adventure) or adventure.casefold()
        rows.append({
            "adventure": adventure,
            "requesters": sorted(requesters[adventure], key=lambda r: (r["rank"] or 9, r["name"].casefold())),
            "in_catalog": info is not None,
            "suggested_name": catalog_name if catalog_name and catalog_name != adventure else None,
            "hours": info["hours"] if info else "",
            "tier": info["tier"] if info else None,
            "prepped": bool(info and info.get("prepped")),
            "last_run": last_run.get(adventure),
            "first_added": first_added.get(adventure),
            "duplicates": [other for other in groups[key] if other != adventure],
        })
    return rows


def find_played_matches(entries: list[dict], logged_players: list[dict]) -> list[dict]:
    """Wishlist entries whose player was logged (by /gotime) in a session of that adventure.

    ``checked`` is True when the latest such session started after the request
    was made; a request made after playing may be a replay request, so it is
    left for the admin to decide. Both timestamps are naive UTC from the DB.
    """
    names = _player_names(entries)
    catalog = build_wishlist_catalog(entries)
    by_key = {(entry["discord_user_id"], entry["adventure"]): entry for entry in entries}

    latest: dict[tuple[int, str], dict] = {}
    for row in logged_players:
        adventure = match_wishlist_adventure(catalog, row["session_name"])
        key = (row["discord_user_id"], adventure)
        if not adventure or key not in by_key:
            continue
        if key not in latest or row["session_starts_at"] > latest[key]["session_starts_at"]:
            latest[key] = row

    matches = []
    for (user_id, adventure), row in latest.items():
        requested = by_key[(user_id, adventure)].get("created_at")
        played = row["session_starts_at"]
        matches.append({
            "user_id": user_id,
            "name": names.get(user_id) or f"user {user_id}",
            "adventure": adventure,
            "session_name": row["session_name"],
            "played_at": played.replace(tzinfo=timezone.utc),
            "requested_at": requested.replace(tzinfo=timezone.utc) if requested else None,
            "checked": requested is None or played > requested,
        })
    matches.sort(key=lambda m: (m["played_at"], m["adventure"].casefold(), m["name"].casefold()), reverse=True)
    return matches


def build_player_rows(entries: list[dict]) -> list[dict]:
    """Players with their requests as ``picks``: Top 3 first, by rank, then the rest by name."""
    ranks = {(entry["discord_user_id"], entry["adventure"]): entry.get("top_rank") for entry in entries}
    players = build_player_wishlists(entries)
    for player in players:
        picks = [
            {"adventure": adventure, "rank": ranks.get((player["discord_user_id"], adventure))}
            for adventure in player["adventures"]
        ]
        player["picks"] = sorted(picks, key=lambda pick: (pick["rank"] or 9, pick["adventure"].casefold()))
    return players


def last_played_by_player(logged_players: list[dict]) -> dict[int, datetime]:
    """Most recent /gotime-logged session per player (naive UTC, as stored)."""
    latest: dict[int, datetime] = {}
    for row in logged_players:
        user_id, started = row["discord_user_id"], row["session_starts_at"]
        if user_id not in latest or started > latest[user_id]:
            latest[user_id] = started
    return latest


def run_next_sort_key(row: dict) -> tuple:
    """Simple rules first: more active Top 3 players, then more #1s, #2s, #3s,
    then more active "also interested" players, then the longest Top 3 wait."""
    counts = [sum(1 for r in row["top"] if r["rank"] == rank) for rank in (1, 2, 3)]
    return (-len(row["top"]), *(-count for count in counts), -len(row["also"]), -row["longest_wait_days"])


def build_run_next(
    entries: list[dict],
    logged_players: list[dict],
    *,
    weeks: int,
    now: datetime | None = None,
) -> list[dict]:
    """Adventures in at least one active player's Top 3, best candidate first.

    Active means a /gotime-logged session in the last ``weeks`` weeks. Inactive
    players' picks are listed separately and don't count toward the order.
    """
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(tzinfo=None)
    cutoff = now - timedelta(weeks=weeks)
    last_played = last_played_by_player(logged_players)
    names = _player_names(entries)

    by_adventure: dict[str, dict] = {}
    for entry in entries:
        user_id = entry["discord_user_id"]
        played = last_played.get(user_id)
        since = entry.get("top_since")
        person = {
            "id": user_id,
            "name": names.get(user_id) or f"user {user_id}",
            "rank": entry.get("top_rank"),
            "wait_days": (now - since).days if since else None,
            "last_played": played.replace(tzinfo=timezone.utc) if played else None,
        }
        row = by_adventure.setdefault(entry["adventure"], {
            "adventure": entry["adventure"], "top": [], "also": [], "inactive": [],
        })
        if not played or played < cutoff:
            row["inactive"].append(person)
        elif person["rank"]:
            row["top"].append(person)
        else:
            row["also"].append(person)

    rows = []
    for row in by_adventure.values():
        if not row["top"]:
            continue
        row["top"].sort(key=lambda p: (p["rank"], -(p["wait_days"] or 0)))
        row["also"].sort(key=lambda p: p["name"].casefold())
        row["inactive"].sort(key=lambda p: (p["rank"] or 9, p["name"].casefold()))
        row["longest_wait_days"] = max(p["wait_days"] or 0 for p in row["top"])
        rows.append(row)
    rows.sort(key=lambda row: row["adventure"].casefold())
    rows.sort(key=run_next_sort_key)
    return rows


def picker_players(
    members: list[dict] | None,
    entries: list[dict],
    logged_players: list[dict] | None = None,
    *,
    now: datetime | None = None,
) -> list[dict]:
    """Players offered in the add form: Discord members when available, else everyone on the wishlist or in
    ``logged_players``.

    With ``logged_players``, each player also gets ``played_days``: days since their last
    /gotime-logged session, or None if they have none.
    """
    if members:
        players = [dict(m) for m in sorted(members, key=lambda m: m["name"].casefold())]
    else:
        players = [
            {"id": player["discord_user_id"], "name": player["display_name"]}
            for player in build_player_wishlists(entries)
        ]
        known = {player["id"] for player in players}
        logged_names = {row["discord_user_id"]: row.get("display_name") for row in logged_players or []}  # newest wins
        players += [
            {"id": user_id, "name": name or f"user {user_id}"}
            for user_id, name in logged_names.items() if user_id not in known
        ]
        players.sort(key=lambda player: player["name"].casefold())
    if logged_players is not None:
        now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(tzinfo=None)
        last_played = last_played_by_player(logged_players)
        for player in players:
            played = last_played.get(player["id"])
            player["played_days"] = max((now - played).days, 0) if played else None
    return players
