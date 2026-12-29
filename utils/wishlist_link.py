"""Signed links from the bot that sign a player in to the wishlist page (web/player.py) without calling Discord.

The bot makes a link for whoever ran a command, and the page checks the signature. Both need the same
``WISHLIST_LINK_SECRET``. A link works once (``db.claim_signin_link``) and only for ``LINK_MINUTES``.
"""

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from dataclasses import dataclass

from utils.log import log
from utils.wishlist_format import WEB_LINK_NOTE, WISHLIST_WEB_URL

LINK_MINUTES = 10
SIGNIN_PATH = "signin"
SECRET_MIN_LEN = 32  # anyone with a link could otherwise guess a short secret offline
_NAME_MAX_LEN = 32  # Discord's own limit; keeps the link short


class BadLink(Exception):
    """The link is malformed, expired, or not signed with our secret."""


@dataclass(frozen=True)
class LinkClaims:
    user_id: int
    guild_id: int
    nonce: str
    name: str


def load_link_secret() -> str | None:
    """The shared secret, or None when sign-in links are off."""
    secret = os.getenv("WISHLIST_LINK_SECRET", "").strip()
    if secret and len(secret) < SECRET_MIN_LEN:
        log(f"[wishlist link] WISHLIST_LINK_SECRET is under {SECRET_MIN_LEN} characters, so sign-in links are off.")
        return None
    return secret or None


def _encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _sign(secret: str, payload: str) -> str:
    return _encode(hmac.new(secret.encode(), f"wishlist-signin:{payload}".encode(), hashlib.sha256).digest())


def make_token(secret: str, *, user_id: int, guild_id: int, name: str) -> str:
    expires = int(time.time()) + LINK_MINUTES * 60
    claims = [user_id, guild_id, expires, secrets.token_urlsafe(12), name[:_NAME_MAX_LEN]]
    payload = _encode(json.dumps(claims, ensure_ascii=False, separators=(",", ":")).encode())
    return f"{payload}.{_sign(secret, payload)}"


def read_token(secret: str, token: str) -> LinkClaims:
    payload, _, signature = token.partition(".")
    if not hmac.compare_digest(signature.encode(), _sign(secret, payload).encode()):
        raise BadLink("bad signature")
    # Signed by the bot from here on, so the contents can be trusted.
    user_id, guild_id, expires, nonce, name = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    if time.time() >= expires:
        raise BadLink("expired")
    return LinkClaims(user_id, guild_id, nonce, name)


def web_link_note(user, guild) -> str:
    """The web page line for a private reply to ``user``: a sign-in link, or the plain link when that isn't possible.

    Only use it in ephemeral replies. Outside a server there is no membership to vouch for, so no sign-in link.
    """
    secret = load_link_secret()
    if not secret or guild is None:
        return WEB_LINK_NOTE
    token = make_token(secret, user_id=user.id, guild_id=guild.id, name=user.display_name)
    return (
        f"You can also click [here]({WISHLIST_WEB_URL}{SIGNIN_PATH}?t={token}) to edit your wishlist on the web.\n"
        f"-# This link signs you in, so don't share it. It works once, for {LINK_MINUTES} minutes."
    )
