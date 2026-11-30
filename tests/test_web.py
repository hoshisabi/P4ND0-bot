from datetime import datetime, timezone

import pytest

from utils.adventure_catalog import parse_catalog
from web.discord_members import display_name, parse_members
from web.wishlist_view import build_adventure_rows, find_played_matches, picker_players

CATALOG = parse_catalog({"adventures": [
    {"n": "Spider Hunt", "c": "PS-DC-PUB-15", "h": "2", "t": 1, "i": "1"},
    {"n": "Absent without Leave", "c": "PS-DC-PUB-10", "h": "2", "t": 2, "i": "2"},
]})


def _entry(adventure, user_id, name, created=None):
    return {
        "adventure": adventure,
        "discord_user_id": user_id,
        "display_name": name,
        "created_at": created or datetime(2026, 1, 1),
    }


def test_rows_flag_catalog_spelling_and_duplicates():
    entries = [
        _entry("PS-DC-PUB-15 Spider Hunt", 1, "Alice"),
        _entry("spider hunt", 2, "Bob"),
        _entry("Homebrew Thing", 3, "Cara"),
    ]
    rows = {row["adventure"]: row for row in build_adventure_rows(entries, [], CATALOG)}

    exact = rows["PS-DC-PUB-15 Spider Hunt"]
    assert exact["in_catalog"] and exact["suggested_name"] is None
    assert exact["tier"] == 1 and exact["hours"] == "2"
    assert exact["duplicates"] == ["spider hunt"]

    loose = rows["spider hunt"]
    assert loose["suggested_name"] == "PS-DC-PUB-15 Spider Hunt"
    assert loose["duplicates"] == ["PS-DC-PUB-15 Spider Hunt"]

    homebrew = rows["Homebrew Thing"]
    assert not homebrew["in_catalog"] and homebrew["suggested_name"] is None
    assert homebrew["duplicates"] == []


def test_rows_use_newest_display_name_and_last_run():
    entries = [
        _entry("Absent without Leave", 1, "Old Nick", datetime(2026, 1, 1)),
        _entry("PS-DC-PUB-15 Spider Hunt", 1, "New Nick", datetime(2026, 2, 1)),
    ]
    recent = [{"name": "PS-DC-PUB-10 Absent without Leave", "startsAt": "2026-11-20T00:00:00Z"}]
    rows = {row["adventure"]: row for row in build_adventure_rows(entries, recent, CATALOG)}

    assert rows["Absent without Leave"]["requesters"] == [{"id": 1, "name": "New Nick", "rank": None}]
    assert rows["Absent without Leave"]["last_run"].date().isoformat() == "2026-11-19"  # Eastern
    assert rows["PS-DC-PUB-15 Spider Hunt"]["last_run"] is None


def test_played_matches_check_only_sessions_after_the_request():
    entries = [
        _entry("PS-DC-PUB-10", 1, "Mark", datetime(2026, 7, 1)),           # code only; session has full title
        _entry("PS-DC-PUB-11 Fallen for You", 2, "Pat", datetime(2026, 6, 25)),
        _entry("PS-DC-PUB-15 Spider Hunt", 3, "Ken", datetime(2026, 7, 1)),  # never logged playing it
    ]
    logged = [
        {"session_name": "PS-DC-PUB-10 Absent without Leave", "session_starts_at": datetime(2026, 8, 12, 16), "discord_user_id": 1},
        {"session_name": "PS-DC-PUB-11 Fallen for You", "session_starts_at": datetime(2026, 6, 24, 16), "discord_user_id": 2},
        {"session_name": "PS-DC-PUB-15 Spider Hunt", "session_starts_at": datetime(2026, 8, 1, 16), "discord_user_id": 9},
    ]
    matches = find_played_matches(entries, logged)

    assert [(m["name"], m["adventure"], m["checked"]) for m in matches] == [
        ("Mark", "PS-DC-PUB-10", True),
        ("Pat", "PS-DC-PUB-11 Fallen for You", False),
    ]
    assert matches[0]["session_name"] == "PS-DC-PUB-10 Absent without Leave"


def test_played_matches_use_latest_session():
    entries = [_entry("PS-DC-PUB-11 Fallen for You", 2, "Pat", datetime(2026, 7, 1))]
    logged = [
        {"session_name": "PS-DC-PUB-11 Fallen for You", "session_starts_at": datetime(2026, 6, 24, 16), "discord_user_id": 2},
        {"session_name": "PS-DC-PUB-11 Fallen for You", "session_starts_at": datetime(2026, 9, 1, 16), "discord_user_id": 2},
    ]
    [match] = find_played_matches(entries, logged)
    assert match["played_at"].month == 9 and match["checked"]


def test_picker_falls_back_to_wishlist_players():
    entries = [_entry("X", 5, "Eve")]
    assert picker_players(None, entries) == [{"id": 5, "name": "Eve"}]
    members = [{"id": 2, "name": "zed"}, {"id": 1, "name": "Amy"}]
    assert [m["name"] for m in picker_players(members, entries)] == ["Amy", "zed"]


def test_member_display_name_precedence_and_bots_dropped():
    raw = [
        {"nick": "Nick", "user": {"id": "1", "username": "u1", "global_name": "G1"}},
        {"nick": None, "user": {"id": "2", "username": "u2", "global_name": "G2"}},
        {"user": {"id": "3", "username": "u3"}},
        {"user": {"id": "4", "username": "botty", "bot": True}},
    ]
    assert [display_name(m) for m in raw[:3]] == ["Nick", "G2", "u3"]
    assert parse_members(raw) == [
        {"id": 1, "name": "Nick"},
        {"id": 2, "name": "G2"},
        {"id": 3, "name": "u3"},
    ]


# --- HTTP layer, with the database and Discord stubbed out ---

@pytest.fixture
def client(monkeypatch):
    pytest.importorskip("starlette", reason="web dependency group not installed")
    from starlette.testclient import TestClient

    from web import app as web_app

    state = {"entries": [
        _entry("PS-DC-PUB-15 Spider Hunt", 1, "Alice"),
        _entry("PS-DC-PUB-15 Spider Hunt", 2, "Bob"),
    ], "removed": None, "added": [], "renamed": None}

    def remove_entries(adventure, ids):
        state["removed"] = (adventure, ids)
        return [e for e in state["entries"] if ids is None or e["discord_user_id"] in ids]

    monkeypatch.setattr(web_app.db, "get_adventure_wishlist", lambda: state["entries"])
    monkeypatch.setattr(web_app.db, "get_recent_warhorn_sessions", lambda limit=8: [])
    monkeypatch.setattr(
        web_app.db, "get_adventure_wishlist_for_user",
        lambda uid: [e for e in state["entries"] if e["discord_user_id"] == uid],
    )
    monkeypatch.setattr(
        web_app.db, "add_adventure_wishlist",
        lambda uid, adv, name, by: state["added"].append((uid, adv, name)) or True,
    )
    monkeypatch.setattr(web_app.db, "remove_adventure_wishlist_entries", remove_entries)
    monkeypatch.setattr(web_app.db, "get_logged_session_players", lambda: [
        {"session_name": "PS-DC-PUB-15 Spider Hunt", "session_starts_at": datetime(2026, 3, 1, 16), "discord_user_id": 2},
    ])
    state["removed_pairs"] = []
    monkeypatch.setattr(
        web_app.db, "remove_adventure_wishlist",
        lambda uid, adv: state["removed_pairs"].append((uid, adv)) or True,
    )
    monkeypatch.setattr(
        web_app.db, "rename_adventure_wishlist",
        lambda old, new: state.update(renamed=(old, new)) or {"moved": 2, "merged": 0},
    )
    monkeypatch.setattr(
        web_app.discord_members, "get_members",
        lambda force=False: ([{"id": 1, "name": "Alice"}, {"id": 3, "name": "Cara"}], None),
    )
    monkeypatch.setattr(web_app, "get_catalog", lambda: CATALOG)
    return TestClient(web_app.app, base_url="http://127.0.0.1:8765", follow_redirects=False), state


def test_index_renders_both_views(client):
    http, _ = client
    page = http.get("/?tab=wishlist")
    assert page.status_code == 200
    assert "PS-DC-PUB-15 Spider Hunt" in page.text and "Cara" in page.text
    assert "Bob" in http.get("/?tab=wishlist&view=player").text


def test_index_defaults_to_plan_and_keeps_tab_after_actions(client):
    http, _ = client
    page = http.get("/").text
    assert "Run next" in page and 'id="add-panel"' not in page
    response = http.post("/remove", data={"tab": "cleanup", "weeks": "8", "adventure": "PS-DC-PUB-15 Spider Hunt", "user_id": "2"})
    assert "tab=cleanup" in response.headers["location"] and "weeks=8" in response.headers["location"]


def test_add_resolves_catalog_name_and_skips_existing(client):
    http, state = client
    response = http.post("/add", data={"adventure": "spider hunt", "user_id": ["1", "3"]})
    assert response.status_code == 303
    assert state["added"] == [(3, "PS-DC-PUB-15 Spider Hunt", "Cara")]
    assert "Already listed: Alice" in response.headers["location"].replace("+", " ").replace("%3A", ":")


def test_remove_selected_and_everyone(client):
    http, state = client
    http.post("/remove", data={"adventure": "PS-DC-PUB-15 Spider Hunt", "user_id": "2"})
    assert state["removed"] == ("PS-DC-PUB-15 Spider Hunt", [2])
    http.post("/remove", data={"adventure": "PS-DC-PUB-15 Spider Hunt", "everyone": "1"})
    assert state["removed"] == ("PS-DC-PUB-15 Spider Hunt", None)


def test_remove_without_selection_deletes_nothing(client):
    http, state = client
    response = http.post("/remove", data={"adventure": "PS-DC-PUB-15 Spider Hunt"})
    assert response.status_code == 303 and state["removed"] is None


def test_played_section_and_remove_played(client):
    http, state = client
    page = http.get("/?tab=cleanup").text
    assert "Played it" in page
    assert 'value="2:PS-DC-PUB-15 Spider Hunt" checked' in page

    response = http.post("/remove-played", data={"entry": ["2:PS-DC-PUB-15 Spider Hunt", "junk", "x:y"]})
    assert response.status_code == 303
    assert state["removed_pairs"] == [(2, "PS-DC-PUB-15 Spider Hunt")]


def test_remove_played_with_nothing_checked(client):
    http, state = client
    http.post("/remove-played", data={})
    assert state["removed_pairs"] == []


def test_rename(client):
    http, state = client
    http.post("/rename", data={"old": "spider hunt", "new": "PS-DC-PUB-15 Spider Hunt"})
    assert state["renamed"] == ("spider hunt", "PS-DC-PUB-15 Spider Hunt")


def test_cross_site_post_refused(client):
    http, state = client
    response = http.post(
        "/remove",
        data={"adventure": "PS-DC-PUB-15 Spider Hunt", "everyone": "1"},
        headers={"Origin": "https://evil.example"},
    )
    assert response.status_code == 403 and state["removed"] is None


def test_foreign_host_refused(client):
    from starlette.testclient import TestClient  # the client fixture already skipped if missing

    from web import app as web_app

    other = TestClient(web_app.app, base_url="http://attacker.example")
    assert other.get("/").status_code == 400
