import re
import time
from datetime import datetime
from urllib.parse import parse_qs, urlparse

import mysql.connector
import pytest
import requests
from starlette.testclient import TestClient

from web import discord_login, player

URL = "https://wishlist.example"
SETTINGS = player.Settings(URL, "client", "client-secret", "42", "session-secret")
ME, OTHER = 1, 2
REAL_FETCH_PLAYER = discord_login.fetch_player


class FakeDb:
    def __init__(self):
        self.rows = []
        self.put(ME, "Mine <b>", 1)
        self.put(OTHER, "Theirs", 1)

    def put(self, user_id, adventure, rank=None):
        self.rows.append({
            "discord_user_id": user_id, "adventure": adventure, "display_name": "x",
            "created_at": datetime(2026, 1, 1), "top_rank": rank,
        })

    def names(self, user_id):
        return [r["adventure"] for r in self.rows if r["discord_user_id"] == user_id]

    def get_adventure_wishlist(self):
        return self.rows

    def get_adventure_wishlist_for_user(self, user_id):
        return [r for r in self.rows if r["discord_user_id"] == user_id]

    def get_recent_warhorn_sessions(self, limit):
        return []

    def add_adventure_wishlist(self, user_id, adventure, display_name, added_by):
        assert added_by == user_id
        self.put(user_id, adventure)
        return True

    def remove_adventure_wishlist(self, user_id, adventure):
        before = len(self.rows)
        self.rows = [r for r in self.rows if (r["discord_user_id"], r["adventure"]) != (user_id, adventure)]
        return len(self.rows) < before

    def set_adventure_wishlist_rank(self, user_id, adventure, rank):
        if adventure not in self.names(user_id):
            return None
        return [adventure] if rank else []


@pytest.fixture
def fake_db(monkeypatch):
    fake = FakeDb()
    monkeypatch.setattr(player, "db", fake)
    monkeypatch.setattr(player, "get_catalog", lambda: [])
    return fake


@pytest.fixture
def client(fake_db, monkeypatch):
    monkeypatch.setattr(discord_login, "fetch_player", lambda code, **kw: discord_login.Player(ME, "Alice"))
    return TestClient(player.create_app(SETTINGS), base_url=URL)  # not entered, so the catalog isn't fetched


def start_login(client):
    response = client.get("/login", follow_redirects=False)
    return parse_qs(urlparse(response.headers["location"]).query)


def sign_in(client):
    """Sign in and return the page's form token."""
    state = start_login(client)["state"][0]
    page = client.get("/auth/callback", params={"code": "abc", "state": state})
    return re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)


def test_login_redirect_asks_for_identity_and_membership(client):
    query = start_login(client)
    assert query["scope"] == ["identify guilds.members.read"]
    assert query["redirect_uri"] == [f"{URL}/auth/callback"]


def test_signed_out_sees_no_data_and_cannot_change_any(client, fake_db):
    page = client.get("/")
    assert "Sign in with Discord" in page.text and "Mine" not in page.text
    assert client.get("/api/suggest?q=theirs").status_code == 401
    for path in ("/add", "/remove", "/rank"):
        client.post(path, data={"adventure": "Mine <b>", "csrf": ""})
    assert fake_db.names(ME) == ["Mine <b>"]


def test_signed_in_sees_only_their_list_escaped(client):
    sign_in(client)
    page = client.get("/")
    assert "Mine &lt;b&gt;" in page.text and "Mine <b>" not in page.text
    assert "Theirs" not in page.text
    assert page.headers["cache-control"] == "no-store"
    assert "script-src 'self'" in page.headers["content-security-policy"]


def test_session_cookie_flags(client):
    response = client.get("/login", follow_redirects=False)
    cookie = response.headers["set-cookie"].lower()
    assert cookie.startswith("__host-wishlist=")
    for flag in ("httponly", "secure", "samesite=lax", "path=/;"):
        assert flag in cookie
    assert "domain=" not in cookie


def test_add_remove_rank_use_the_session_player(client, fake_db):
    csrf = sign_in(client)
    client.post("/add", data={"csrf": csrf, "adventure": "  New   Thing ", "user_id": OTHER})
    assert fake_db.names(ME) == ["Mine <b>", "New Thing"]

    page = client.post("/remove", data={"csrf": csrf, "adventure": "Theirs", "user_id": OTHER})
    assert "isn&#39;t on your list" in page.text
    page = client.post("/rank", data={"csrf": csrf, "adventure": "Theirs", "rank": "1", "user_id": OTHER})
    assert "isn&#39;t on your list" in page.text
    assert fake_db.names(OTHER) == ["Theirs"]

    client.post("/remove", data={"csrf": csrf, "adventure": "New Thing"})
    assert fake_db.names(ME) == ["Mine <b>"]


def test_add_reports_an_existing_request(client, fake_db):
    csrf = sign_in(client)
    page = client.post("/add", data={"csrf": csrf, "adventure": "mine b"})
    assert "already on your list" in page.text
    assert fake_db.names(ME) == ["Mine <b>"]


@pytest.mark.parametrize("csrf", ["", "wrong", "ünicode"])
def test_posts_need_the_form_token(client, fake_db, csrf):
    sign_in(client)
    page = client.post("/remove", data={"csrf": csrf, "adventure": "Mine <b>"})
    assert "Nothing was changed" in page.text
    assert fake_db.names(ME) == ["Mine <b>"]


def test_cross_site_post_refused(client, fake_db):
    csrf = sign_in(client)
    response = client.post(
        "/remove", data={"csrf": csrf, "adventure": "Mine <b>"}, headers={"Origin": "https://evil.example"}
    )
    assert response.status_code == 403
    assert fake_db.names(ME) == ["Mine <b>"]


@pytest.mark.parametrize("state", ["", "wrong", "ünicode"])
def test_callback_needs_the_state_from_this_browser(client, monkeypatch, state):
    monkeypatch.setattr(discord_login, "fetch_player", lambda *a, **kw: pytest.fail("code was exchanged"))
    start_login(client)
    page = client.get("/auth/callback", params={"code": "abc", "state": state})
    assert "link expired" in page.text and "Sign in with Discord" in page.text


@pytest.mark.parametrize("error, text", [
    (discord_login.NotAMember(), "only for members"),
    (requests.ConnectionError("secret detail"), "sign-in didn&#39;t work"),
])
def test_failed_sign_in_leaves_you_signed_out(client, monkeypatch, error, text):
    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(discord_login, "fetch_player", fail)
    state = start_login(client)["state"][0]
    page = client.get("/auth/callback", params={"code": "abc", "state": state})
    assert text in page.text and "secret detail" not in page.text
    assert "Sign in with Discord" in client.get("/").text


def rate_limited(headers, text="error code: 1015"):
    response = requests.Response()
    response.status_code = 429
    response.url = f"{discord_login.API}/oauth2/token"
    response.headers.update(headers)
    response._content = text.encode()
    return response


@pytest.mark.parametrize("headers, wait", [
    ({"Retry-After": "2"}, "a minute"),
    ({"Retry-After": "600.2"}, "about 11 minutes"),
    ({"Retry-After": "7200"}, "about 2 hours"),
    ({"Retry-After": "soon"}, "a while"),
    ({"Retry-After": "inf"}, "a while"),
    ({}, "a while"),
])
def test_rate_limited_sign_in_says_how_long_and_logs_it(client, monkeypatch, headers, wait):
    logged = []
    monkeypatch.setattr(player, "log", logged.append)
    monkeypatch.setattr(discord_login, "fetch_player", REAL_FETCH_PLAYER)
    monkeypatch.setattr(requests.Session, "post", lambda self, url, **kw: rate_limited(headers))
    state = start_login(client)["state"][0]
    page = client.get("/auth/callback", params={"code": "abc", "state": state})
    assert f"Please wait {wait} before" in page.text and "1015" not in page.text
    assert f"Retry-After: {headers.get('Retry-After')}" in logged[0] and "1015" in logged[0]
    assert "client-secret" not in logged[0]


def test_session_expires(client, monkeypatch):
    csrf = sign_in(client)
    later = time.time() + player.SESSION_SECONDS + 5
    monkeypatch.setattr(player.time, "time", lambda: later)
    assert "Sign in with Discord" in client.get("/").text
    assert "Nothing was changed" in client.post("/remove", data={"csrf": csrf, "adventure": "Mine <b>"}).text


def test_logout(client):
    csrf = sign_in(client)
    assert "Sign in with Discord" in client.post("/logout", data={"csrf": csrf}).text


def test_health_check_ignores_host_but_pages_do_not(client):
    assert client.get("/healthz", headers={"Host": "10.0.0.1:10000"}).text == "ok"
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 400


def test_database_outage_hides_details(client, fake_db):
    sign_in(client)

    def down(*args, **kwargs):
        raise mysql.connector.Error("secret-host refused")

    fake_db.get_adventure_wishlist_for_user = down
    response = client.get("/")
    assert response.status_code == 503 and "secret" not in response.text


def test_hosted_settings_are_required(monkeypatch):
    monkeypatch.setattr(player, "load_dotenv", lambda: None)
    monkeypatch.delenv("PLAYER_WEB_URL", raising=False)
    for name in ("DISCORD_CLIENT_ID", "DISCORD_CLIENT_SECRET", "WEB_GUILD_ID"):
        monkeypatch.setenv(name, "x")
    monkeypatch.delenv("SESSION_SECRET", raising=False)
    monkeypatch.setenv("RENDER_EXTERNAL_URL", URL)
    with pytest.raises(RuntimeError, match="SESSION_SECRET"):
        player.load_settings()
    monkeypatch.setenv("SESSION_SECRET", "s")
    assert player.load_settings().redirect_uri == f"{URL}/auth/callback"


class FakeResponse:
    def __init__(self, body, status_code=200):
        self.body, self.status_code = body, status_code

    def json(self):
        return self.body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


@pytest.mark.parametrize("member_status", [200, 404])
def test_fetch_player(monkeypatch, member_status):
    def get(self, url, **kwargs):
        assert kwargs["headers"] == {"Authorization": "Bearer token"}
        if url.endswith("/users/@me"):
            return FakeResponse({"id": "7", "username": "alice", "global_name": "Alice"})
        assert url.endswith("/users/@me/guilds/42/member")
        return FakeResponse({"nick": "Ali"}, member_status)

    monkeypatch.setattr(requests.Session, "post", lambda self, url, **kw: FakeResponse({"access_token": "token"}))
    monkeypatch.setattr(requests.Session, "get", get)
    call = dict(client_id="c", client_secret="s", redirect_uri="r", guild_id="42")
    if member_status == 404:
        with pytest.raises(discord_login.NotAMember):
            discord_login.fetch_player("code", **call)
    else:
        assert discord_login.fetch_player("code", **call) == discord_login.Player(7, "Ali")
