"""The admin page as served by the hosted site, under /admin."""

import re
import time
from datetime import datetime

import pytest
from starlette.testclient import TestClient
from test_player import SETTINGS, URL, FakeDb, sign_in

from web import app as web_app
from web import discord_login, player

DAN = web_app.ADMIN_DISCORD_ID
POSTS = [route.path for route in web_app.ADMIN_ROUTES if "POST" in route.methods]


class AdminDb(FakeDb):
    """FakeDb plus the admin page's calls. ``writes`` records every change the admin page makes."""

    def __init__(self):
        super().__init__()
        self.writes = []

    def get_logged_session_players(self):
        return [{
            "session_name": "Something", "session_starts_at": datetime(2026, 12, 1), "discord_user_id": 77,
            "display_name": "Logged Only",
        }]

    def add_adventure_wishlist(self, *args):
        self.writes.append(("add", *args))
        return True

    def remove_adventure_wishlist(self, *args):
        self.writes.append(("remove_played", *args))
        return True

    def remove_adventure_wishlist_entries(self, *args):
        self.writes.append(("remove", *args))
        return [{"discord_user_id": 2, "display_name": "x"}]

    def rename_adventure_wishlist(self, *args):
        self.writes.append(("rename", *args))
        return {"moved": 1, "merged": 0}

    def set_adventure_wishlist_rank(self, *args):
        self.writes.append(("rank", *args))
        return [args[1]]


@pytest.fixture
def fake_db(monkeypatch):
    fake = AdminDb()
    for module in (player, web_app):
        monkeypatch.setattr(module, "db", fake)
        monkeypatch.setattr(module, "get_catalog", lambda: [])
    monkeypatch.delenv("DISCORD_TOKEN", raising=False)
    monkeypatch.setattr(web_app.discord_members, "get_members", lambda force=False: (None, "no token"))
    return fake


@pytest.fixture
def client(fake_db):
    return TestClient(player.create_app(SETTINGS), base_url=URL, follow_redirects=False)


def sign_in_as(client, monkeypatch, user_id):
    monkeypatch.setattr(discord_login, "fetch_player", lambda code, **kw: discord_login.Player(user_id, "Someone"))
    client.follow_redirects = True
    csrf = sign_in(client)
    client.follow_redirects = False
    return csrf


FORM = {"adventure": "Theirs", "user_id": "2", "entry": "2:Theirs", "old": "Theirs", "new": "New", "rank": "1"}


def test_every_admin_page_sends_signed_out_visitors_to_sign_in(client, fake_db):
    assert client.get("/admin").headers["location"] == "/admin/"
    responses = [client.get("/admin/"), *(client.post(f"/admin{path}", data=FORM) for path in POSTS)]
    assert len(POSTS) == 6
    for response in responses:
        assert (response.status_code, response.headers["location"]) == (303, "/login?next=admin")
        assert "Theirs" not in response.text
    assert fake_db.writes == []


def test_every_admin_page_refuses_other_players(client, fake_db, monkeypatch):
    csrf = sign_in_as(client, monkeypatch, 1)
    assert "/admin" not in client.get("/").text
    responses = [client.get("/admin/")]
    responses += [client.post(f"/admin{path}", data={**FORM, "csrf": csrf}) for path in POSTS]
    for response in responses:
        assert response.status_code == 403 and "Theirs" not in response.text
    assert fake_db.writes == []


@pytest.mark.parametrize("csrf", ["", "wrong"])
def test_every_admin_post_needs_the_form_token(client, fake_db, monkeypatch, csrf):
    sign_in_as(client, monkeypatch, DAN)
    for path in POSTS:
        assert client.post(f"/admin{path}", data={**FORM, "csrf": csrf}).status_code == 403
    assert fake_db.writes == []


def test_admin_cross_site_post_refused(client, fake_db, monkeypatch):
    csrf = sign_in_as(client, monkeypatch, DAN)
    response = client.post("/admin/remove", data={**FORM, "csrf": csrf}, headers={"Origin": "https://evil.example"})
    assert response.status_code == 403 and fake_db.writes == []


def test_admin_sign_in_is_shorter_than_a_players(client, fake_db, monkeypatch):
    csrf = sign_in_as(client, monkeypatch, DAN)
    later = time.time() + player.ADMIN_SESSION_SECONDS + 5
    monkeypatch.setattr(player.time, "time", lambda: later)
    assert client.get("/admin/").headers["location"] == "/login?next=admin"
    assert client.post("/admin/remove", data={**FORM, "csrf": csrf}).status_code == 303
    assert fake_db.writes == []
    assert client.get("/").status_code == 200 and "Sign out" in client.get("/").text


def test_sign_in_returns_to_admin_only_when_asked(client, monkeypatch):
    monkeypatch.setattr(discord_login, "fetch_player", lambda code, **kw: discord_login.Player(DAN, "Dan"))
    for query, landing in (("?next=admin", "/admin/"), ("?next=https://evil.example", "/"), ("", "/")):
        location = client.get(f"/login{query}").headers["location"]
        state = re.search(r"state=([^&]+)", location).group(1)
        response = client.get("/auth/callback", params={"code": "abc", "state": state})
        assert response.headers["location"] == landing


@pytest.mark.parametrize("tab", ["plan", "cleanup", "wishlist", "wishlist&view=player"])
def test_admin_pages_stay_under_admin(client, monkeypatch, tab):
    csrf = sign_in_as(client, monkeypatch, DAN)
    assert 'href="/admin/"' in client.get("/").text
    page = client.get(f"/admin/?tab={tab}")
    assert page.status_code == 200 and page.headers["cache-control"] == "no-store"
    assert "local only" not in page.text and "Reload Discord members" not in page.text
    forms = re.findall(r'<form method="post".*?</form>', page.text, re.S)
    for form in forms:
        assert 'action="/admin/' in form and f'name="csrf" value="{csrf}"' in form
    assert not re.search(r'href="/\?', page.text)


def test_picker_offers_players_from_logged_sessions(client, monkeypatch):
    sign_in_as(client, monkeypatch, DAN)
    assert "Logged Only" in client.get("/admin/?tab=wishlist").text


def test_admin_actions_change_the_wishlist_and_return_to_admin(client, fake_db, monkeypatch):
    csrf = sign_in_as(client, monkeypatch, DAN)
    for path in POSTS:
        data = {**FORM, "csrf": csrf, "tab": "wishlist"}
        if path == "/add":
            data.update(adventure="Fresh", user_id="77")
        response = client.post(f"/admin{path}", data=data)
        assert response.status_code == 303 and response.headers["location"].startswith("/admin/?tab=wishlist")
    assert fake_db.writes == [
        ("add", 77, "Fresh", "Logged Only", DAN),
        ("remove", "Theirs", [2]),
        ("remove_played", 2, "Theirs"),
        ("rename", "Theirs", "New"),
        ("rank", 2, "Theirs", 1),
    ]
