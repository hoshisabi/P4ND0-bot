"""Local admin page for the adventure wishlist (proof of concept).

No login: it binds to 127.0.0.1 and refuses other Host headers and
cross-site form posts. It reads and writes the live bot database.
"""

import asyncio
import os
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode, urlparse

from dotenv import load_dotenv
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, RedirectResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from utils import db
from utils.adventure_catalog import (
    fetch_catalog,
    find_matching_name,
    get_catalog,
    load_prepped_names,
    mark_prepped,
    resolve_adventure_name,
    set_catalog,
    suggest_adventures,
    SUGGESTED_HOURS,
)
from utils.log import log
from utils.warhorn_api import parse_warhorn_dt
from utils.wishlist_format import build_browse_catalog, build_wishlist_catalog
from web import discord_members
from web.wishlist_view import (
    EASTERN,
    build_adventure_rows,
    build_player_rows,
    build_run_next,
    find_played_matches,
    picker_players,
)

HERE = Path(__file__).resolve().parent
ACTIVE_WEEKS_CHOICES = (4, 6, 8, 12)
DEFAULT_ACTIVE_WEEKS = 6
TABS = ("plan", "cleanup", "wishlist")
DEFAULT_TAB = "plan"
LOCAL_HOSTS = ["127.0.0.1", "localhost"]
templates = Jinja2Templates(directory=HERE / "templates")


def _fmt_date(value) -> str:
    if not value:
        return ""
    if value.tzinfo:
        value = value.astimezone(EASTERN)
    return f"{value:%b} {value.day}, {value:%Y}"


def _fmt_short_date(value) -> str:
    """``Nov 25``, with the year only when it isn't this year."""
    if not value:
        return ""
    if value.tzinfo:
        value = value.astimezone(EASTERN)
    if value.year == datetime.now(EASTERN).year:
        return f"{value:%b} {value.day}"
    return _fmt_date(value)


def _asset_version() -> str:
    """Changes whenever a static file changes, so browsers don't keep a stale stylesheet or script."""
    return str(max(int(path.stat().st_mtime) for path in (HERE / "static").iterdir()))


templates.env.filters["date"] = _fmt_date
templates.env.filters["shortdate"] = _fmt_short_date
templates.env.globals["asset_version"] = _asset_version


def _admin_id() -> int | None:
    raw = os.getenv("WEB_ADMIN_DISCORD_ID", "").strip()
    return int(raw) if raw.isdigit() else None


def _load_catalog() -> None:
    try:
        entries = fetch_catalog()
        prepped = mark_prepped(entries, load_prepped_names())
        set_catalog(entries)
        log(f"[web] Loaded {len(entries)} catalog adventures ({prepped} prepped).")
    except Exception as exc:
        log(f"[web] Catalog fetch failed; suggestions will only use wishlist and recent sessions: {exc}")


def _nav(params) -> dict[str, str]:
    """Which tab, list view and activity window to show, from a query string or a posted form."""
    tab = params.get("tab")
    view = params.get("view")
    weeks = str(params.get("weeks") or "")
    return {
        "tab": tab if tab in TABS else DEFAULT_TAB,
        "view": "player" if view == "player" else "adventure",
        "weeks": weeks if weeks.isdigit() and int(weeks) in ACTIVE_WEEKS_CHOICES else str(DEFAULT_ACTIVE_WEEKS),
    }


def _back(nav: dict, message: str, kind: str = "ok", picked: list[int] | None = None) -> RedirectResponse:
    params = {**nav, "msg": message, "kind": kind}
    if picked:
        params["picked"] = ",".join(str(user_id) for user_id in picked)
    return RedirectResponse(f"/?{urlencode(params)}", status_code=303)


def _ids(values) -> list[int]:
    return [int(v) for v in values if str(v).strip().isdigit()]


def _known_names(entries: list[dict]) -> dict[int, str]:
    members, _ = discord_members.get_members()
    return {p["id"]: p["name"] for p in picker_players(members, entries)}


def _recent_choices(recent: list[dict]) -> list[tuple[str, str]]:
    pairs = []
    for session in recent:
        played = parse_warhorn_dt(session["startsAt"]).astimezone(EASTERN)
        pairs.append((session["name"], f"{played:%b} {played.day}"))
    return pairs


# --- pages ---

def index(request: Request):
    nav = _nav(request.query_params)
    weeks = int(nav["weeks"])
    entries = db.get_adventure_wishlist()
    recent = db.get_recent_warhorn_sessions(limit=8)
    members, members_error = discord_members.get_members()
    logged = db.get_logged_session_players()
    adventures = build_adventure_rows(entries, recent, get_catalog())
    played = find_played_matches(entries, logged)
    needs_fix = [a for a in adventures if (not a["in_catalog"]) or a["suggested_name"] or a["duplicates"]]
    return templates.TemplateResponse(request, "index.html", {
        "tab": nav["tab"],
        "view": nav["view"],
        "adventures": adventures,
        "needs_fix": needs_fix,
        "cleanup_count": len(played) + len(needs_fix),
        "prefill_adventure": request.query_params.get("adventure", ""),
        "adventure_info": {row["adventure"]: row for row in adventures},
        "run_next": build_run_next(entries, logged, weeks=weeks),
        "weeks": weeks,
        "weeks_choices": ACTIVE_WEEKS_CHOICES,
        "played": played,
        "players": build_player_rows(entries),
        "picker": picker_players(members, entries, logged),
        "picked": set(_ids(request.query_params.get("picked", "").split(","))),
        "members_error": members_error,
        "recent": [
            {"name": s["name"], "played": parse_warhorn_dt(s["startsAt"])} for s in recent
        ],
        "entry_count": len(entries),
        "catalog_count": len(get_catalog()),
        "msg": request.query_params.get("msg"),
        "kind": request.query_params.get("kind", "ok"),
    })


def suggest(request: Request):
    query = request.query_params.get("q", "")
    entries = db.get_adventure_wishlist()
    wishlist_names = [item["adventure"] for item in build_wishlist_catalog(entries)]
    pairs = suggest_adventures(
        query,
        wishlist_names=wishlist_names,
        recent=_recent_choices(db.get_recent_warhorn_sessions(limit=8)),
        catalog=get_catalog(),
        session_hours=None if request.query_params.get("any_length") == "1" else SUGGESTED_HOURS,
    )
    return JSONResponse([{"label": label, "value": value} for label, value in pairs])


# --- actions ---

async def add(request: Request):
    form = await request.form()
    nav = _nav(form)
    typed = (form.get("adventure") or "").strip()
    user_ids = _ids(form.getlist("user_id"))
    if not typed or not user_ids:
        return _back(nav, "Pick an adventure and at least one player.", "err", user_ids)
    message = await asyncio.to_thread(_add_sync, typed, user_ids)
    # Keep the same players checked, so they can be added to the next adventure in a series.
    return _back(nav, message, picked=user_ids)


def _add_sync(typed: str, user_ids: list[int]) -> str:
    entries = db.get_adventure_wishlist()
    known = [item["adventure"] for item in build_browse_catalog(entries, db.get_recent_warhorn_sessions(limit=8))]
    adventure = resolve_adventure_name(typed, known, get_catalog())
    names = _known_names(entries)
    added, already = [], []
    for user_id in user_ids:
        name = names.get(user_id) or f"user {user_id}"
        mine = [e["adventure"] for e in db.get_adventure_wishlist_for_user(user_id)]
        existing = find_matching_name(adventure, mine, get_catalog())
        if not existing and db.add_adventure_wishlist(user_id, adventure, name, _admin_id()):
            added.append(name)
        else:
            already.append(name)
    parts = []
    if added:
        parts.append(f"Added {adventure} for {', '.join(added)}.")
    if already:
        parts.append(f"Already listed: {', '.join(already)}.")
    if typed != adventure:
        parts.append(f"(Matched from “{typed}”.)")
    return " ".join(parts)


async def remove(request: Request):
    form = await request.form()
    nav = _nav(form)
    adventure = (form.get("adventure") or "").strip()
    everyone = form.get("everyone") == "1"
    user_ids = _ids(form.getlist("user_id"))
    if not adventure or (not everyone and not user_ids):
        return _back(nav, "Select at least one player to remove.", "err")
    removed = await asyncio.to_thread(
        db.remove_adventure_wishlist_entries, adventure, None if everyone else user_ids
    )
    if not removed:
        return _back(nav, f"Nobody was removed from {adventure}.", "err")
    names = ", ".join(row.get("display_name") or f"user {row['discord_user_id']}" for row in removed)
    return _back(nav, f"Removed {names} from {adventure}.")


async def remove_played(request: Request):
    """Remove individual (player, adventure) entries, each posted as ``<user id>:<adventure>``."""
    form = await request.form()
    nav = _nav(form)
    pairs = []
    for value in form.getlist("entry"):
        user_id, sep, adventure = str(value).partition(":")
        if sep and user_id.isdigit() and adventure.strip():
            pairs.append((int(user_id), adventure.strip()))
    if not pairs:
        return _back(nav, "Check at least one entry to remove.", "err")
    removed = await asyncio.to_thread(
        lambda: sum(db.remove_adventure_wishlist(user_id, adventure) for user_id, adventure in pairs)
    )
    return _back(nav, f"Removed {removed} played {'entry' if removed == 1 else 'entries'} from the wishlist.")


async def rank(request: Request):
    """Set one request's Top 3 rank (1-3), or clear it with an empty rank."""
    form = await request.form()
    nav = _nav(form)
    adventure = (form.get("adventure") or "").strip()
    user_ids = _ids([form.get("user_id") or ""])
    raw_rank = (form.get("rank") or "").strip()
    if not adventure or not user_ids or raw_rank not in ("", "1", "2", "3"):
        return _back(nav, "Pick a player, an adventure and a rank.", "err")
    picks = await asyncio.to_thread(
        db.set_adventure_wishlist_rank, user_ids[0], adventure, int(raw_rank) if raw_rank else None
    )
    if picks is None:
        return _back(nav, f"That player has no request for {adventure}.", "err")
    name = _known_names(db.get_adventure_wishlist()).get(user_ids[0]) or f"user {user_ids[0]}"
    listed = "; ".join(f"#{n} {adv}" for n, adv in enumerate(picks, start=1)) or "none"
    return _back(nav, f"Top 3 for {name}: {listed}.")


async def rename(request: Request):
    form = await request.form()
    nav = _nav(form)
    old = (form.get("old") or "").strip()
    new = (form.get("new") or "").strip()
    if not old or not new or old == new:
        return _back(nav, "Enter a different name to rename to.", "err")
    result = await asyncio.to_thread(db.rename_adventure_wishlist, old, new)
    message = f"Renamed {old} → {new}: {result['moved']} moved"
    if result["merged"]:
        message += f", {result['merged']} merged into an existing request"
    return _back(nav, message + ".")


async def refresh_members(request: Request):
    form = await request.form()
    _, error = await asyncio.to_thread(discord_members.get_members, force=True)
    return _back(_nav(form), error or "Reloaded Discord members.", "err" if error else "ok")


# --- safety ---

class SameOriginPostMiddleware:
    """Reject cross-site POSTs. With no login, any web page could otherwise post a form to localhost."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] == "POST":
            headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
            origin = headers.get("origin")
            host = headers.get("host", "")
            fetch_site = headers.get("sec-fetch-site")
            cross_origin = origin is not None and urlparse(origin).netloc != host
            if cross_origin or fetch_site == "cross-site":
                response = PlainTextResponse("Cross-site request refused.", status_code=403)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


@asynccontextmanager
async def lifespan(app):
    load_dotenv()
    ranked = await asyncio.to_thread(db.migrate_wishlist_top_rank)
    if ranked:
        log(f"[web] Added wishlist Top 3 columns; ranked {ranked} entries from each player's oldest requests.")
    asyncio.get_running_loop().run_in_executor(None, _load_catalog)
    yield


def create_app() -> Starlette:
    return Starlette(
        routes=[
            Route("/", index),
            Route("/api/suggest", suggest),
            Route("/add", add, methods=["POST"]),
            Route("/remove", remove, methods=["POST"]),
            Route("/remove-played", remove_played, methods=["POST"]),
            Route("/rename", rename, methods=["POST"]),
            Route("/rank", rank, methods=["POST"]),
            Route("/members/refresh", refresh_members, methods=["POST"]),
            Mount("/static", StaticFiles(directory=HERE / "static"), name="static"),
        ],
        middleware=[
            Middleware(TrustedHostMiddleware, allowed_hosts=LOCAL_HOSTS),
            Middleware(SameOriginPostMiddleware),
        ],
        lifespan=lifespan,
    )


app = create_app()
