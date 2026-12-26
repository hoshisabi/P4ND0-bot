"""Temporary hosting check for Render: can this host reach the bot database, and is the connection encrypted?

It has no login, so the page shows only yes/no answers. Error details go to the log, never to the page.
Remove this module once the player page is deployed.
"""

import threading
import time

from dotenv import load_dotenv
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Route

from utils import db
from utils.log import log

load_dotenv()

CACHE_SECONDS = 60  # the page is public; reloading it must not open a database connection each time

_lock = threading.Lock()
_cache: dict = {"at": None, "result": None}


def check_database() -> dict[str, bool | None]:
    """``reachable``: connected and read the wishlist table. ``encrypted``: None when that couldn't be determined."""
    result: dict[str, bool | None] = {"reachable": False, "encrypted": None}
    try:
        conn = db._connect()
        try:
            cursor = conn.cursor()
            cursor.execute("SHOW SESSION STATUS LIKE 'Ssl_cipher'")
            row = cursor.fetchone()
            result["encrypted"] = bool(row and row[1])
            cursor.execute("SELECT 1 FROM adventure_wishlist LIMIT 1")
            cursor.fetchall()
            result["reachable"] = True
        finally:
            conn.close()
    except Exception as exc:
        log(f"[hosting check] Database check failed: {type(exc).__name__}: {exc}")
    return result


def cached_check() -> dict[str, bool | None]:
    with _lock:
        if _cache["at"] is None or time.monotonic() - _cache["at"] >= CACHE_SECONDS:
            _cache.update(result=check_database(), at=time.monotonic())
        return _cache["result"]


def _word(value: bool | None) -> str:
    return {True: "yes", False: "no", None: "unknown"}[value]


def index(request: Request):
    result = cached_check()
    return PlainTextResponse(
        "P4ND0-bot hosting check\n\n"
        f"Database reachable: {_word(result['reachable'])}\n"
        f"Connection encrypted: {_word(result['encrypted'])}\n",
        headers={"Cache-Control": "no-store"},
    )


def healthz(request: Request):
    """Render's health check. Skips the database so a failed check still deploys and can be read on the page."""
    return PlainTextResponse("ok")


app = Starlette(routes=[Route("/", index), Route("/healthz", healthz)])
