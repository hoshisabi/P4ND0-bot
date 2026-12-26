"""Pieces shared by the local admin page (web.app) and the hosted player page (web.player)."""

from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from starlette.responses import PlainTextResponse
from starlette.templating import Jinja2Templates

from utils.adventure_catalog import fetch_catalog, load_prepped_names, mark_prepped, set_catalog
from utils.log import log
from utils.warhorn_api import parse_warhorn_dt
from web.wishlist_view import EASTERN

HERE = Path(__file__).resolve().parent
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


def load_catalog() -> None:
    try:
        entries = fetch_catalog()
        prepped = mark_prepped(entries, load_prepped_names())
        set_catalog(entries)
        log(f"[web] Loaded {len(entries)} catalog adventures ({prepped} prepped).")
    except Exception as exc:
        log(f"[web] Catalog fetch failed; suggestions will only use wishlist and recent sessions: {exc}")


def recent_choices(recent: list[dict]) -> list[tuple[str, str]]:
    """Recent sessions as `(name, date)` pairs for `suggest_adventures`."""
    pairs = []
    for session in recent:
        played = parse_warhorn_dt(session["startsAt"]).astimezone(EASTERN)
        pairs.append((session["name"], f"{played:%b} {played.day}"))
    return pairs

class SameOriginPostMiddleware:
    """Reject cross-site POSTs. Otherwise any web page could post a form here from the visitor's browser."""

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
