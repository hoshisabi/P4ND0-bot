"""Guild member list over Discord's REST API, using the bot token.

The bot already has the members intent, which the member-list endpoint needs.
"""

import os
import threading
import time

import requests

API = "https://discord.com/api/v10"
CACHE_SECONDS = 300
USER_AGENT = "DiscordBot (https://github.com/hoshisabi/P4ND0-bot, 0.1)"

_lock = threading.Lock()
_cache: dict = {"at": 0.0, "members": None, "error": None}


def display_name(member: dict) -> str:
    """Same precedence as discord.py's ``Member.display_name``."""
    user = member.get("user") or {}
    return member.get("nick") or user.get("global_name") or user.get("username") or str(user.get("id"))


def parse_members(raw: list[dict]) -> list[dict]:
    return [
        {"id": int(member["user"]["id"]), "name": display_name(member)}
        for member in raw
        if member.get("user") and not member["user"].get("bot")
    ]


def _get(session: requests.Session, path: str, **params):
    response = session.get(f"{API}{path}", params=params, timeout=15)
    response.raise_for_status()
    return response.json()


def _resolve_guild_id(session: requests.Session) -> str:
    guild_id = os.getenv("WEB_GUILD_ID")
    if guild_id:
        return guild_id
    guilds = _get(session, "/users/@me/guilds")
    if len(guilds) != 1:
        names = ", ".join(f"{g['name']} ({g['id']})" for g in guilds)
        raise RuntimeError(f"Bot is in {len(guilds)} guilds; set WEB_GUILD_ID to one of: {names}")
    return guilds[0]["id"]


def fetch_members(token: str) -> list[dict]:
    session = requests.Session()
    session.headers.update({"Authorization": f"Bot {token}", "User-Agent": USER_AGENT})
    guild_id = _resolve_guild_id(session)
    raw: list[dict] = []
    after = "0"
    while True:
        page = _get(session, f"/guilds/{guild_id}/members", limit=1000, after=after)
        raw.extend(page)
        if len(page) < 1000:
            break
        after = page[-1]["user"]["id"]
    return parse_members(raw)


def get_members(*, force: bool = False) -> tuple[list[dict] | None, str | None]:
    """Cached ``(members, error)``. ``members`` is None when the fetch failed."""
    with _lock:
        fresh = time.monotonic() - _cache["at"] < CACHE_SECONDS
        if fresh and not force:
            return _cache["members"], _cache["error"]
        token = os.getenv("DISCORD_TOKEN")
        try:
            if not token:
                raise RuntimeError("DISCORD_TOKEN is not set")
            members, error = fetch_members(token), None
        except Exception as exc:  # shown on the page; the add form falls back to known players
            members, error = None, f"Could not load Discord members: {exc}"
        _cache.update(at=time.monotonic(), members=members, error=error)
        return members, error
