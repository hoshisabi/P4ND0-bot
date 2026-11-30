from datetime import datetime, timedelta, timezone

import pytest

from utils.wishlist_rank import initial_top_picks, merged_rank, reorder_top_picks
from web.wishlist_view import build_player_rows, build_run_next, picker_players

NOW = datetime(2026, 11, 29, 12, tzinfo=timezone.utc)
NAIVE_NOW = NOW.replace(tzinfo=None)


def test_reorder_inserts_and_pushes_down():
    assert reorder_top_picks(["A", "B", "C"], "D", 1) == ["D", "A", "B"]
    assert reorder_top_picks(["A", "B", "C"], "D", 3) == ["A", "B", "D"]
    assert reorder_top_picks(["A", "B", "C"], "C", 1) == ["C", "A", "B"]
    assert reorder_top_picks(["A", "B", "C"], "A", 3) == ["B", "C", "A"]


def test_reorder_keeps_ranks_compact_and_unranks():
    assert reorder_top_picks(["A"], "B", 3) == ["A", "B"]
    assert reorder_top_picks([], "A", 2) == ["A"]
    assert reorder_top_picks(["A", "B", "C"], "B", None) == ["A", "C"]
    assert reorder_top_picks(["A"], "Z", None) == ["A"]
    with pytest.raises(ValueError):
        reorder_top_picks([], "A", 4)


def test_merged_rank_keeps_the_better_one():
    assert merged_rank(1, 3) == 1
    assert merged_rank(None, 2) == 2
    assert merged_rank(2, None) == 2
    assert merged_rank(None, None) is None


def _entry(adventure, user_id, name, rank=None, top_days=None):
    return {
        "adventure": adventure,
        "discord_user_id": user_id,
        "display_name": name,
        "created_at": datetime(2026, 6, 1),
        "top_rank": rank,
        "top_since": NAIVE_NOW - timedelta(days=top_days) if top_days is not None else None,
    }


def _played(user_id, days_ago):
    return {"discord_user_id": user_id, "session_name": "x", "session_starts_at": NAIVE_NOW - timedelta(days=days_ago)}


LOGGED = [_played(1, 3), _played(2, 10), _played(3, 20), _played(4, 30), _played(5, 100), _played(1, 200)]


def test_run_next_puts_more_players_first_then_better_ranks():
    entries = [
        # A: two #1 picks
        _entry("A", 1, "Ann", 1, 5), _entry("A", 2, "Bo", 1, 5),
        # B: three #3 picks wins on player count
        _entry("B", 1, "Ann", 3, 5), _entry("B", 3, "Cy", 3, 5), _entry("B", 4, "Di", 3, 5),
        # C: two players like A, but #2s
        _entry("C", 3, "Cy", 2, 50), _entry("C", 4, "Di", 2, 50),
    ]
    rows = build_run_next(entries, LOGGED, weeks=6, now=NOW)
    assert [row["adventure"] for row in rows] == ["B", "A", "C"]


def test_run_next_ties_break_on_also_interested_then_wait():
    entries = [
        _entry("Short wait", 1, "Ann", 1, 2),
        _entry("Long wait", 2, "Bo", 1, 40),
        _entry("Also", 3, "Cy", 1, 1), _entry("Also", 4, "Di"),
    ]
    rows = build_run_next(entries, LOGGED, weeks=6, now=NOW)
    assert [row["adventure"] for row in rows] == ["Also", "Long wait", "Short wait"]
    assert rows[0]["also"][0]["name"] == "Di"
    assert rows[1]["longest_wait_days"] == 40


def test_run_next_ignores_inactive_players():
    entries = [
        _entry("Stale", 5, "Eve", 1, 90),          # Eve last played 100 days ago
        _entry("Live", 4, "Di", 3, 1),
        _entry("Live", 5, "Eve", 1, 90),
        _entry("Never", 6, "Flo", 1, 9),            # no logged session at all
    ]
    rows = build_run_next(entries, LOGGED, weeks=6, now=NOW)
    assert [row["adventure"] for row in rows] == ["Live"]
    assert [p["name"] for p in rows[0]["inactive"]] == ["Eve"]

    wider = build_run_next(entries, LOGGED, weeks=16, now=NOW)
    assert [row["adventure"] for row in wider] == ["Live", "Stale"]


def test_player_rows_list_top_picks_first():
    entries = [_entry("Zed", 1, "Ann"), _entry("Beta", 1, "Ann", 2, 1), _entry("Alpha", 1, "Ann"), _entry("Omega", 1, "Ann", 1, 1)]
    picks = build_player_rows(entries)[0]["picks"]
    assert [(p["adventure"], p["rank"]) for p in picks] == [("Omega", 1), ("Beta", 2), ("Alpha", None), ("Zed", None)]


def test_initial_top_picks_are_each_players_oldest_three():
    entries = [
        {"discord_user_id": 1, "adventure": "Newest", "created_at": datetime(2026, 11, 1)},
        {"discord_user_id": 1, "adventure": "Oldest", "created_at": datetime(2026, 6, 1)},
        {"discord_user_id": 1, "adventure": "Second", "created_at": datetime(2026, 7, 1)},
        {"discord_user_id": 1, "adventure": "Third", "created_at": datetime(2026, 8, 1)},
        {"discord_user_id": 2, "adventure": "Only", "created_at": None},
    ]
    assert initial_top_picks(entries) == {(1, "Oldest"): 1, (1, "Second"): 2, (1, "Third"): 3, (2, "Only"): 1}


def test_picker_players_gets_days_since_last_logged_session():
    members = [{"id": 2, "name": "bea"}, {"id": 1, "name": "Al"}, {"id": 3, "name": "Cy"}]
    logged = [
        {"discord_user_id": 1, "session_starts_at": NAIVE_NOW - timedelta(days=40)},
        {"discord_user_id": 1, "session_starts_at": NAIVE_NOW - timedelta(days=3)},
        {"discord_user_id": 2, "session_starts_at": NAIVE_NOW - timedelta(days=90)},
    ]
    players = picker_players(members, [], logged, now=NOW)
    assert [(p["name"], p["played_days"]) for p in players] == [("Al", 3), ("bea", 90), ("Cy", None)]
    assert "played_days" not in picker_players(members, [])[0]
