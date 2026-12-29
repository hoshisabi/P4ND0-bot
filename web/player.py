"""Hosted wishlist page: players sign in with Discord, or with a link from the bot, and edit their own list.

Dan also gets the admin page, /admin.

The Discord id always comes from the signed session cookie, never from a form or the URL.
Run locally with ``uv run --group web python -m web.player``.
"""

import argparse
import asyncio
import functools
import inspect
import math
import os
import secrets
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from urllib.parse import urlparse

import mysql.connector
import requests
import uvicorn
from dotenv import load_dotenv
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, RedirectResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from utils import db
from utils.adventure_catalog import (
    SUGGESTED_HOURS,
    find_matching_name,
    get_catalog,
    resolve_adventure_name,
    suggest_adventures,
)
from utils.log import log
from utils.wishlist_format import build_browse_catalog, build_wishlist_catalog
from utils.wishlist_link import BadLink, LinkClaims, load_link_secret, read_token
from utils.wishlist_rank import TOP_PICKS
from web import discord_login
from web.app import ADMIN_DISCORD_ID, ADMIN_ROUTES
from web.common import HERE, SameOriginPostMiddleware, load_catalog, recent_choices, templates
from web.wishlist_view import build_adventure_rows

LOCAL_URL = "http://127.0.0.1:8765"
CALLBACK_PATH = "/auth/callback"
# Server membership is only checked at sign-in, so this is also how long someone who left keeps access.
SESSION_SECONDS = 7 * 24 * 60 * 60
ADMIN_SESSION_SECONDS = 12 * 60 * 60  # /admin asks for a new sign-in after this
ADMIN_HOME = "/admin/"
NAME_MAX_LEN = 255  # adventure_wishlist.adventure and display_name
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
        "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    ),
    "Referrer-Policy": "same-origin",  # "no-referrer" would send Origin: null and fail the same-origin check
    "X-Content-Type-Options": "nosniff",
}


@dataclass(frozen=True)
class Settings:
    base_url: str
    client_id: str
    client_secret: str
    guild_id: str
    session_secret: str
    link_secret: str | None = None  # shared with the bot; None turns sign-in links off

    @property
    def redirect_uri(self) -> str:
        return self.base_url + CALLBACK_PATH

    @property
    def https(self) -> bool:
        return self.base_url.startswith("https://")


def load_settings() -> Settings:
    load_dotenv()

    def env(name: str) -> str:
        return os.getenv(name, "").strip()

    # Render sets RENDER_EXTERNAL_URL; PLAYER_WEB_URL overrides it for a custom domain.
    base_url = (env("PLAYER_WEB_URL") or env("RENDER_EXTERNAL_URL") or LOCAL_URL).rstrip("/")
    local = urlparse(base_url).hostname == "127.0.0.1"
    if not local and not base_url.startswith("https://"):
        raise RuntimeError("PLAYER_WEB_URL must start with https://")
    session_secret = env("SESSION_SECRET")
    if local and not session_secret:
        session_secret = secrets.token_urlsafe(32)  # restarting signs you out
    values = {
        "DISCORD_CLIENT_ID": env("DISCORD_CLIENT_ID"),
        "DISCORD_CLIENT_SECRET": env("DISCORD_CLIENT_SECRET"),
        "WEB_GUILD_ID": env("WEB_GUILD_ID"),
        "SESSION_SECRET": session_secret,
    }
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise RuntimeError(f"Missing settings: {', '.join(missing)}")
    return Settings(base_url, *values.values(), link_secret=load_link_secret())


# --- session ---

def _player(request: Request) -> discord_login.Player | None:
    session = request.session
    if not session.get("user_id") or time.time() - session.get("signed_in_at", 0) > SESSION_SECONDS:
        return None
    return discord_login.Player(id=int(session["user_id"]), name=session["name"])


def _home(request: Request, message: str | None = None, kind: str = "ok") -> RedirectResponse:
    if message:
        request.session["flash"] = [message, kind]
    return RedirectResponse("/", status_code=303)


async def _posted(request: Request):
    """``(player, form)`` for a signed-in POST with the session's form token, otherwise ``(None, None)``."""
    player = _player(request)
    form = await request.form()
    expected = request.session.get("csrf", "")
    if not player or not expected or not secrets.compare_digest(str(form.get("csrf", "")).encode(), expected.encode()):
        return None, None
    return player, form


def _expired(request: Request) -> RedirectResponse:
    return _home(request, "Nothing was changed. Reload or sign in again, then retry.", "err")


# --- sign-in ---

def login(request: Request):
    settings: Settings = request.app.state.settings
    state = secrets.token_urlsafe(32)
    request.session["oauth_state"] = state
    request.session["to_admin"] = request.query_params.get("next") == "admin"
    return RedirectResponse(
        discord_login.authorize_url(settings.client_id, settings.redirect_uri, state), status_code=303
    )


def _start_session(request: Request, player: discord_login.Player) -> None:
    request.session.clear()
    request.session.update({
        "user_id": str(player.id),
        "name": player.name[:NAME_MAX_LEN],
        "signed_in_at": int(time.time()),
        "csrf": secrets.token_urlsafe(32),
    })


def _link_hint(request: Request) -> str:
    """Points people whose Discord sign-in failed at the bot's links, which don't need Discord to answer us."""
    if not request.app.state.settings.link_secret:
        return ""
    return " You can also run /wishlist list in Discord and use the link in the reply."


def _rate_limit_message(retry_after: int | None) -> str:
    if retry_after is None:
        wait = "a while"
    elif retry_after <= 60:
        wait = "a minute"
    elif retry_after <= 90 * 60:
        wait = f"about {math.ceil(retry_after / 60)} minutes"
    else:
        wait = f"about {math.ceil(retry_after / 3600)} hours"
    return f"Discord is limiting sign-ins from this site right now. Please wait {wait} before trying again."


def callback(request: Request):
    settings: Settings = request.app.state.settings
    expected = request.session.pop("oauth_state", None)
    to_admin = request.session.pop("to_admin", False)
    state = request.query_params.get("state", "")
    if not expected or not secrets.compare_digest(state.encode(), expected.encode()):
        return _home(request, "That sign-in link expired. Please sign in again.", "err")
    code = request.query_params.get("code")
    if not code:
        return _home(request, "Sign-in was cancelled.", "err")
    try:
        player = discord_login.fetch_player(
            code,
            client_id=settings.client_id,
            client_secret=settings.client_secret,
            redirect_uri=settings.redirect_uri,
            guild_id=settings.guild_id,
        )
    except discord_login.NotAMember:
        return _home(request, "This page is only for members of the PandoDnD Discord server.", "err")
    except discord_login.RateLimited as exc:
        log(f"[player] Discord sign-in rate limited: {exc}")
        return _home(request, _rate_limit_message(exc.retry_after) + _link_hint(request), "err")
    except requests.RequestException as exc:
        log(f"[player] Discord sign-in failed: {type(exc).__name__}: {exc}")
        return _home(request, "Discord sign-in didn't work. Please try again in a minute." + _link_hint(request), "err")
    _start_session(request, player)
    return RedirectResponse(ADMIN_HOME, status_code=303) if to_admin else _home(request)


def _read_link(request: Request, token: str) -> LinkClaims | None:
    settings: Settings = request.app.state.settings
    if not settings.link_secret:
        log("[player] Sign-in link refused: WISHLIST_LINK_SECRET is not set here.")
        return None
    try:
        claims = read_token(settings.link_secret, token)
    except BadLink as exc:
        # "bad signature" on a fresh link means the bot and this page have different secrets.
        log(f"[player] Sign-in link refused: {exc}")
        return None
    if str(claims.guild_id) != settings.guild_id:
        log("[player] Sign-in link refused: made in another server")
        return None
    return claims


def _link_refused(request: Request) -> RedirectResponse:
    if _player(request):
        return _home(request)  # clicking an old link again while signed in
    return _home(
        request,
        "That sign-in link didn't work. It may have expired or been used already. "
        "Run /wishlist list in Discord for a new one.",
        "err",
    )


def link_page(request: Request):
    """Ask before signing in: a link preview or scanner that opens the page must not use the link up."""
    token = request.query_params.get("t", "")
    claims = _read_link(request, token)
    if not claims:
        return _link_refused(request)
    return templates.TemplateResponse(request, "player.html", {"signin": {"name": claims.name, "token": token}})


async def link_signin(request: Request):
    form = await request.form()
    claims = _read_link(request, str(form.get("t") or ""))
    if not claims or not await asyncio.to_thread(db.claim_signin_link, claims.nonce):
        return _link_refused(request)
    _start_session(request, discord_login.Player(claims.user_id, claims.name))
    return _home(request)


async def logout(request: Request):
    player, _ = await _posted(request)
    if player:
        request.session.clear()
    return _home(request)


# --- admin ---

def admin_only(endpoint):
    """Run an admin page handler only for Dan, signed in recently, and for POSTs only with the session's form token."""
    @functools.wraps(endpoint)
    async def guarded(request: Request):
        player = _player(request)
        if player and player.id != ADMIN_DISCORD_ID:
            return PlainTextResponse("This page is only for the wishlist admin.", status_code=403)
        if not player or time.time() - request.session["signed_in_at"] > ADMIN_SESSION_SECONDS:
            return RedirectResponse("/login?next=admin", status_code=303)
        if request.method not in ("GET", "HEAD") and not (await _posted(request))[0]:
            return PlainTextResponse("Nothing was changed. Go back, reload the page and try again.", status_code=403)
        if inspect.iscoroutinefunction(endpoint):
            return await endpoint(request)
        return await run_in_threadpool(endpoint, request)

    return guarded


# --- wishlist ---

def build_my_list(entries: list[dict], recent: list[dict], catalog: list[dict]) -> tuple[list[dict], list[dict]]:
    """One player's entries with catalog details, as ``(Top 3, also interested)``."""
    details = {row["adventure"]: row for row in build_adventure_rows(entries, recent, catalog)}
    rows = [{**details[entry["adventure"]], "rank": entry.get("top_rank")} for entry in entries]
    top = sorted((row for row in rows if row["rank"]), key=lambda row: row["rank"])
    return top, [row for row in rows if not row["rank"]]


def index(request: Request):
    player = _player(request)
    context = {
        "player": player,
        "flash": request.session.pop("flash", None),
        "links_on": bool(request.app.state.settings.link_secret),
    }
    if player:
        top, others = build_my_list(
            db.get_adventure_wishlist_for_user(player.id), db.get_recent_warhorn_sessions(limit=8), get_catalog()
        )
        context.update(
            top=top, others=others, csrf=request.session["csrf"], ranks=range(1, TOP_PICKS + 1),
            is_admin=player.id == ADMIN_DISCORD_ID,
        )
    return templates.TemplateResponse(request, "player.html", context)


def suggest(request: Request):
    if not _player(request):
        return JSONResponse([], status_code=401)
    pairs = suggest_adventures(
        request.query_params.get("q", "")[:NAME_MAX_LEN],
        wishlist_names=[item["adventure"] for item in build_wishlist_catalog(db.get_adventure_wishlist())],
        recent=recent_choices(db.get_recent_warhorn_sessions(limit=8)),
        catalog=get_catalog(),
        session_hours=None if request.query_params.get("any_length") == "1" else SUGGESTED_HOURS,
    )
    return JSONResponse([{"label": label, "value": value} for label, value in pairs])


async def add(request: Request):
    player, form = await _posted(request)
    if not player:
        return _expired(request)
    typed = " ".join(str(form.get("adventure") or "").split())
    if not typed or len(typed) > NAME_MAX_LEN:
        return _home(request, f"Enter an adventure name, up to {NAME_MAX_LEN} characters.", "err")
    return _home(request, *await asyncio.to_thread(_add_sync, player, typed))


def _add_sync(player: discord_login.Player, typed: str) -> tuple[str, str]:
    known = [
        item["adventure"]
        for item in build_browse_catalog(db.get_adventure_wishlist(), db.get_recent_warhorn_sessions(limit=8))
    ]
    adventure = resolve_adventure_name(typed, known, get_catalog())
    if not adventure:
        return "Enter an adventure name.", "err"
    mine = [entry["adventure"] for entry in db.get_adventure_wishlist_for_user(player.id)]
    existing = find_matching_name(adventure, mine, get_catalog())
    if existing or not db.add_adventure_wishlist(player.id, adventure, player.name, player.id):
        return f"{existing or adventure} is already on your list.", "err"
    rank = next(
        (e.get("top_rank") for e in db.get_adventure_wishlist_for_user(player.id) if e["adventure"] == adventure), None
    )
    message = f"Added {adventure}. "
    message += f"It's your #{rank} pick." if rank else "Your Top 3 is full, so it's under Also interested."
    if typed != adventure:
        message += f" (Matched from “{typed}”.)"
    return message, "ok"


async def remove(request: Request):
    player, form = await _posted(request)
    if not player:
        return _expired(request)
    adventure = str(form.get("adventure") or "").strip()
    if not adventure or not await asyncio.to_thread(db.remove_adventure_wishlist, player.id, adventure):
        return _home(request, "That adventure isn't on your list.", "err")
    return _home(request, f"Removed {adventure}.")


async def rank(request: Request):
    player, form = await _posted(request)
    if not player:
        return _expired(request)
    adventure = str(form.get("adventure") or "").strip()
    raw_rank = str(form.get("rank") or "")
    if raw_rank not in ("", *(str(n) for n in range(1, TOP_PICKS + 1))):
        return _home(request, "Pick a rank from the list.", "err")
    picks = await asyncio.to_thread(
        db.set_adventure_wishlist_rank, player.id, adventure, int(raw_rank) if raw_rank else None
    )
    if picks is None:
        return _home(request, "That adventure isn't on your list.", "err")
    if adventure in picks:
        return _home(request, f"{adventure} is now your #{picks.index(adventure) + 1} pick.")
    return _home(request, f"{adventure} is now under Also interested.")


# --- app ---

def healthz(request: Request):
    """Render's health check. Doesn't touch the database, so a database outage doesn't restart the page."""
    return PlainTextResponse("ok")


async def database_error(request: Request, exc: Exception):
    log(f"[player] Database error on {request.url.path}: {type(exc).__name__}: {exc}")
    return PlainTextResponse("The wishlist database can't be reached right now. Please try again soon.", status_code=503)


class SecurityHeadersMiddleware:
    """Add the security headers, and stop browsers and proxies from keeping anything but static files."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                extra = dict(SECURITY_HEADERS)
                if not scope["path"].startswith("/static/"):
                    extra["Cache-Control"] = "no-store"
                message["headers"] = [*message["headers"], *((k.lower().encode(), v.encode()) for k, v in extra.items())]
            await send(message)

        await self.app(scope, receive, send_with_headers if scope["type"] == "http" else send)


@asynccontextmanager
async def lifespan(app):
    # Before serving, unlike the admin page: a sleeping host often wakes for someone about to add an adventure.
    await asyncio.to_thread(load_catalog)
    yield


def create_app(settings: Settings | None = None) -> Starlette:
    settings = settings or load_settings()
    site = Starlette(
        routes=[
            Route("/", index),
            Route("/login", login),
            Route(CALLBACK_PATH, callback),
            Route("/signin", link_page),
            Route("/signin", link_signin, methods=["POST"]),
            Route("/logout", logout, methods=["POST"]),
            Route("/api/suggest", suggest),
            Route("/add", add, methods=["POST"]),
            Route("/remove", remove, methods=["POST"]),
            Route("/rank", rank, methods=["POST"]),
            Route("/admin", lambda request: RedirectResponse(ADMIN_HOME, status_code=303)),
            Mount("/admin", routes=[Route(r.path, admin_only(r.endpoint), methods=r.methods) for r in ADMIN_ROUTES]),
            Mount("/static", StaticFiles(directory=HERE / "static"), name="static"),
        ],
        middleware=[
            Middleware(SecurityHeadersMiddleware),
            Middleware(TrustedHostMiddleware, allowed_hosts=[urlparse(settings.base_url).hostname]),
            Middleware(SameOriginPostMiddleware),
            Middleware(
                SessionMiddleware,
                secret_key=settings.session_secret,
                session_cookie="__Host-wishlist" if settings.https else "wishlist",
                max_age=SESSION_SECONDS,
                same_site="lax",
                https_only=settings.https,
            ),
        ],
        exception_handlers={mysql.connector.Error: database_error},
    )
    site.state.settings = settings
    # /healthz sits outside the host check, because the host's own probe may not use the public hostname.
    return Starlette(routes=[Route("/healthz", healthz), Mount("/", site)], lifespan=lifespan)


def main() -> None:
    parser = argparse.ArgumentParser(description="Player wishlist page, on this machine only.")
    parser.add_argument("--port", type=int, default=8765, help="Discord only accepts redirects registered for the app")
    args = parser.parse_args()
    uvicorn.run("web.player:create_app", factory=True, host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
