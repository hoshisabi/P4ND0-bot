from decimal import Decimal

from scripts.backfill_rewards import build_records, parse_page, split_post

PAGE = """---
adventure: AB-DC-01
players:
  - player: Ann
    character: "Axe"
    class: Fighter 1
  - player: Bo
    character: Bow
    class: Ranger 1
---
Story.

## Rewards

- **Gold**: 1,000.5 gp each
- **Downtime**: 5 days
- **Streaming hours**: 2
- **Wand**

## Other
"""


def corrections(**posts):
    return {"dm_user_id": 9, "guild_id": 1, "players": {"Ann": 11, "Bo": None}, "posts": posts}


def message(text, message_id="100", timestamp="2026-07-09T01:00:00+00:00"):
    return {"id": message_id, "content": text, "timestamp": timestamp, "mentions": []}


def test_split_post_variants():
    assert split_post("Rewards: AB-DC-01 Title. 108.33gp each, 10 downtime days, Hat") == (
        "AB-DC-01 Title", "108.33gp each, 10 downtime days, Hat")
    assert split_post("AB-DC-01 Title: Rewards: 62gp each, 10 downtime") == ("AB-DC-01 Title", "62gp each, 10 downtime")
    assert split_post("AB-DC 02 A Title 833.33gp, 2 streaming hours")[0] == "AB-DC 02 A Title"
    assert split_post("AB-DC-01 Title, 166.67, 3 hours streaming")[0] == "AB-DC-01 Title"
    assert split_post("Plus 2 streaming hours.") is None
    assert split_post("> quoted AB-DC-01, 10 downtime") is None
    assert split_post("!item AB-DC-01") is None


def test_page_gives_the_roster_and_differences_are_reported():
    page = parse_page("2026-07-08.md", PAGE)
    assert page["gold"] == Decimal("1000.5") and page["rewards"].endswith("**Wand**")
    sessions = [{"id": 4, "warhorn_session_id": "w", "name": "AB-DC-01 Title", "date": "2026-07-08"},
                {"id": 5, "warhorn_session_id": "x", "name": "AB-DC-02 Gone", "date": "2026-07-15"}]
    posts = [message("AB-DC-01 Title, 10 downtime, 2 hours streaming, 1000gp, Wand\n<@9> <@11> <@12>")]
    records, notes = build_records(posts, {"2026-07-08": page}, sessions, [], corrections())
    record = records[0]
    assert record["reward"]["session_id"] == 4 and record["reward"]["downtime_days"] == 10
    assert record["items"] == ["Wand"]
    assert record["recipients"] == [
        {"discord_user_id": 11, "player_name": "Ann", "character_name": "Axe"},
        {"discord_user_id": None, "player_name": "Bo", "character_name": "Bow"},
    ]
    text = "\n".join(notes)
    assert "downtime is 10 on the post (kept), 5" in text and "gold is" not in text
    assert "left out): 12" in text and "not tagged on the post: Bo" in text
    assert "2026-07-15: AB-DC-02 Gone" in text


def test_without_a_page_tags_are_recipients_or_they_are_unknown():
    posts = [message("AB-DC-01 T, 10 downtime, 5gp <@9> <@11>"),
             message("AB-DC-02 T, 10 downtime, 5gp", "101")]
    records, _ = build_records(posts, {}, [], [], corrections())
    assert [p["discord_user_id"] for p in records[0]["recipients"]] == [11]
    assert records[0]["reward"]["recipients_known"] and not records[1]["reward"]["recipients_known"]


def test_corrections_override_and_replaced_posts_get_no_roster():
    page = parse_page("2026-07-08.md", PAGE)
    posts = [message("AB-DC-09 Wrong, 10 downtime, 5gp", "1"), message("AB-DC-01 T, 10 downtime, 5gp", "2"),
             message("just words", "3")]
    records, _ = build_records(posts, {"2026-07-08": page}, [], [], corrections(**{
        "1": {"replaced_by": "2"}, "2": {"gold": 7.5}, "3": {"force": True, "adventure": "AB-DC-03 X", "date": "2026-01-02"},
    }))
    assert records[0]["recipients"] == [] and records[0]["replaced_by"] == "2"
    assert records[1]["reward"]["gold_gp"] == Decimal("7.5")
    assert records[2]["reward"]["session_date"] == "2026-01-02"
