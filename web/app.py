"""Admin page for the adventure wishlist. It reads and writes the live bot database.

``app`` here is the local version. It has no login: it binds to 127.0.0.1 and refuses other Host headers and
cross-site form posts. The hosted version is ``web.player``, which serves ``ADMIN_ROUTES`` under /admin and checks
every request against ``ADMIN_DISCORD_ID``.
"""

import asyncio
import os
from contextlib import asynccontextmanager
from urllib.parse import urlencode

from dotenv import load_dotenv
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from utils import db
from utils.adventure_catalog import (
    find_matching_name,
    get_catalog,
    resolve_adventure_name,
    suggest_adventures,
    SUGGESTED_HOURS,
)
from utils.log import log
from utils.warhorn_api import parse_warhorn_dt
from utils.wishlist_format import build_browse_catalog, build_wishlist_catalog
from web import discord_members
from web.common import HERE, SameOriginPostMiddleware, load_catalog, recent_choices, templates
from web.wishlist_view import (
    build_adventure_rows,
    build_player_rows,
    build_run_next,
    find_played_matches,
    picker_players,
)

ACTIVE_WEEKS_CHOICES = (4, 6, 8, 12)
DEFAULT_ACTIVE_WEEKS = 6
TABS = ("plan", "cleanup", "wishlist")
DEFAULT_TAB = "plan"
LOCAL_HOSTS = ["127.0.0.1", "localhost"]
ADMIN_DISCORD_ID = 264848977340399619  # Dan: the only account allowed on the hosted page, and added_by for new rows


def _base(request: Request) -> str:
    """Where this page is mounted: "" locally, "/admin" when hosted."""
    return request.scope.get("root_path", "").rstrip("/")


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


def _back(
    request: Request, nav: dict, message: str, kind: str = "ok", picked: list[int] | None = None
) -> RedirectResponse:
    params = {**nav, "msg": message, "kind": kind}
    if picked:
        params["picked"] = ",".join(str(user_id) for user_id in picked)
    return RedirectResponse(f"{_base(request)}/?{urlencode(params)}", status_code=303)


def _ids(values) -> list[int]:
    return [int(v) for v in values if str(v).strip().isdigit()]


def _known_names(entries: list[dict]) -> dict[int, str]:
    members, _ = discord_members.get_members()
    return {p["id"]: p["name"] for p in picker_players(members, entries, db.get_logged_session_players())}


# --- pages ---

def index(request: Request):
    nav = _nav(request.query_params)
    weeks = int(nav["weeks"])
    entries = db.get_adventure_wishlist()
    recent = db.get_recent_warhorn_sessions(limit=8)
    members, members_error = discord_members.get_members()
    hosted = bool(_base(request))
    can_load_members = not hosted or bool(os.getenv("DISCORD_TOKEN"))  # the bot token isn't on the web host
    logged = db.get_logged_session_players()
    adventures = build_adventure_rows(entries, recent, get_catalog())
    played = find_played_matches(entries, logged)
    needs_fix = [a for a in adventures if (not a["in_catalog"]) or a["suggested_name"] or a["duplicates"]]
    return templates.TemplateResponse(request, "index.html", {
        "base": _base(request),
        "hosted": hosted,
        "csrf": request.session["csrf"] if hosted else None,
        "can_load_members": can_load_members,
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
        recent=recent_choices(db.get_recent_warhorn_sessions(limit=8)),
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
        return _back(request, nav, "Pick an adventure and at least one player.", "err", user_ids)
    message = await asyncio.to_thread(_add_sync, typed, user_ids)
    # Keep the same players checked, so they can be added to the next adventure in a series.
    return _back(request, nav, message, picked=user_ids)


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
        if not existing and db.add_adventure_wishlist(user_id, adventure, name, ADMIN_DISCORD_ID):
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
        return _back(request, nav, "Select at least one player to remove.", "err")
    removed = await asyncio.to_thread(
        db.remove_adventure_wishlist_entries, adventure, None if everyone else user_ids
    )
    if not removed:
        return _back(request, nav, f"Nobody was removed from {adventure}.", "err")
    names = ", ".join(row.get("display_name") or f"user {row['discord_user_id']}" for row in removed)
    return _back(request, nav, f"Removed {names} from {adventure}.")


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
        return _back(request, nav, "Check at least one entry to remove.", "err")
    removed = await asyncio.to_thread(
        lambda: sum(db.remove_adventure_wishlist(user_id, adventure) for user_id, adventure in pairs)
    )
    return _back(request, nav, f"Removed {removed} played {'entry' if removed == 1 else 'entries'} from the wishlist.")


async def rank(request: Request):
    """Set one request's Top 3 rank (1-3), or clear it with an empty rank."""
    form = await request.form()
    nav = _nav(form)
    adventure = (form.get("adventure") or "").strip()
    user_ids = _ids([form.get("user_id") or ""])
    raw_rank = (form.get("rank") or "").strip()
    if not adventure or not user_ids or raw_rank not in ("", "1", "2", "3"):
        return _back(request, nav, "Pick a player, an adventure and a rank.", "err")
    picks = await asyncio.to_thread(
        db.set_adventure_wishlist_rank, user_ids[0], adventure, int(raw_rank) if raw_rank else None
    )
    if picks is None:
        return _back(request, nav, f"That player has no request for {adventure}.", "err")
    name = _known_names(db.get_adventure_wishlist()).get(user_ids[0]) or f"user {user_ids[0]}"
    listed = "; ".join(f"#{n} {adv}" for n, adv in enumerate(picks, start=1)) or "none"
    return _back(request, nav, f"Top 3 for {name}: {listed}.")


async def rename(request: Request):
    form = await request.form()
    nav = _nav(form)
    old = (form.get("old") or "").strip()
    new = (form.get("new") or "").strip()
    if not old or not new or old == new:
        return _back(request, nav, "Enter a different name to rename to.", "err")
    result = await asyncio.to_thread(db.rename_adventure_wishlist, old, new)
    message = f"Renamed {old} → {new}: {result['moved']} moved"
    if result["merged"]:
        message += f", {result['merged']} merged into an existing request"
    return _back(request, nav, message + ".")


async def refresh_members(request: Request):
    form = await request.form()
    _, error = await asyncio.to_thread(discord_members.get_members, force=True)
    return _back(request, _nav(form), error or "Reloaded Discord members.", "err" if error else "ok")


@asynccontextmanager
async def lifespan(app):
    load_dotenv()
    ranked = await asyncio.to_thread(db.migrate_wishlist_top_rank)
    if ranked:
        log(f"[web] Added wishlist Top 3 columns; ranked {ranked} entries from each player's oldest requests.")
    asyncio.get_running_loop().run_in_executor(None, load_catalog)
    yield


ADMIN_ROUTES = [
    Route("/", index),
    Route("/add", add, methods=["POST"]),
    Route("/remove", remove, methods=["POST"]),
    Route("/remove-played", remove_played, methods=["POST"]),
    Route("/rename", rename, methods=["POST"]),
    Route("/rank", rank, methods=["POST"]),
    Route("/members/refresh", refresh_members, methods=["POST"]),
]


def create_app() -> Starlette:
    return Starlette(
        routes=[
            *ADMIN_ROUTES,
            Route("/api/suggest", suggest),  # hosted, the player page's own /api/suggest answers
            Mount("/static", StaticFiles(directory=HERE / "static"), name="static"),
        ],
        middleware=[
            Middleware(TrustedHostMiddleware, allowed_hosts=LOCAL_HOSTS),
            Middleware(SameOriginPostMiddleware),
        ],
        lifespan=lifespan,
    )


app = create_app()
