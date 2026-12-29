"""Signing in to the player page with a link from the bot."""

import re
import time

import pytest
from starlette.testclient import TestClient
from test_player import ME, OTHER, URL, FakeDb, rate_limited, start_login

from utils import wishlist_link
from web import discord_login, player

SECRET = "s" * 40
SETTINGS = player.Settings(URL, "client", "client-secret", "42", "session-secret", SECRET)
REFUSED = "That sign-in link didn&#39;t work"


class LinkDb(FakeDb):
    def __init__(self):
        super().__init__()
        self.used = set()

    def claim_signin_link(self, nonce):
        if nonce in self.used:
            return False
        self.used.add(nonce)
        return True


@pytest.fixture
def fake_db(monkeypatch):
    fake = LinkDb()
    monkeypatch.setattr(player, "db", fake)
    monkeypatch.setattr(player, "get_catalog", lambda: [])
    monkeypatch.setattr(discord_login, "fetch_player", lambda *a, **kw: pytest.fail("called Discord"))
    return fake


def new_client(settings=SETTINGS):
    return TestClient(player.create_app(settings), base_url=URL)


@pytest.fixture
def client(fake_db):
    return new_client()


def token(secret=SECRET, user_id=ME, guild_id=42, name="Alice <b>"):
    return wishlist_link.make_token(secret, user_id=user_id, guild_id=guild_id, name=name)


def test_link_asks_first_then_signs_in_without_discord(client, fake_db):
    link = token()
    page = client.get("/signin", params={"t": link})
    assert "Sign in as Alice &lt;b&gt;?" in page.text
    assert not fake_db.used and "Sign in with Discord" in client.get("/").text

    page = client.post("/signin", data={"t": re.search(r'name="t" value="([^"]+)"', page.text).group(1)})
    assert "Mine &lt;b&gt;" in page.text and "Theirs" not in page.text


def test_link_works_once(client, fake_db):
    link = token()
    client.post("/signin", data={"t": link})
    other_browser = new_client()
    assert REFUSED in other_browser.post("/signin", data={"t": link}).text
    assert "Sign in with Discord" in other_browser.get("/").text
    # In the browser that is already signed in, the old link just opens the list.
    page = client.post("/signin", data={"t": link})
    assert REFUSED not in page.text and "Mine &lt;b&gt;" in page.text


def tampered():
    """Another player's payload with this player's signature."""
    return token(user_id=OTHER).split(".")[0] + "." + token().split(".")[1]


@pytest.mark.parametrize("bad", ["", ".", "abc", "ünicode.ü", token(secret="x" * 40), token(guild_id=43), tampered()])
def test_bad_links_are_refused(client, fake_db, bad):
    assert REFUSED in client.get("/signin", params={"t": bad}).text
    assert REFUSED in client.post("/signin", data={"t": bad}).text
    assert not fake_db.used and "Sign in with Discord" in client.get("/").text


def test_expired_link_is_refused(client, monkeypatch):
    link = token()
    later = time.time() + wishlist_link.LINK_MINUTES * 60 + 1
    monkeypatch.setattr(wishlist_link.time, "time", lambda: later)
    assert REFUSED in client.post("/signin", data={"t": link}).text


def test_links_are_off_without_a_secret(fake_db):
    client = new_client(player.Settings(URL, "client", "client-secret", "42", "session-secret"))
    assert REFUSED in client.post("/signin", data={"t": token()}).text
    assert "/wishlist list</code> in Discord and use" not in client.get("/").text


def test_cross_site_sign_in_is_refused(client, fake_db):
    response = client.post("/signin", data={"t": token()}, headers={"Origin": "https://evil.example"})
    assert response.status_code == 403 and not fake_db.used


def test_link_does_not_open_the_admin_page_for_other_players(client):
    client.post("/signin", data={"t": token()})
    assert client.get("/admin/").status_code == 403


def test_rate_limit_message_points_to_the_links(client, monkeypatch):
    def limited(*args, **kwargs):
        raise discord_login.RateLimited(rate_limited({"Retry-After": "600"}))

    monkeypatch.setattr(discord_login, "fetch_player", limited)
    state = start_login(client)["state"][0]
    page = client.get("/auth/callback", params={"code": "abc", "state": state})
    assert "about 10 minutes" in page.text and "use the link in the reply" in page.text
