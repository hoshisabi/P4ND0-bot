"""Discord sign-in for the player page (OAuth2 authorization code grant).

Membership is checked with the player's own token (``guilds.members.read``), so the host doesn't need the bot token.
The token is used for those two lookups and then dropped; it is never stored or logged.
"""

from dataclasses import dataclass
from urllib.parse import urlencode

import requests

from web.discord_members import API, USER_AGENT, display_name

AUTHORIZE_URL = "https://discord.com/oauth2/authorize"
SCOPES = "identify guilds.members.read"
TIMEOUT = 15


class NotAMember(Exception):
    """Signed in to Discord, but not in the server."""


@dataclass(frozen=True)
class Player:
    id: int
    name: str


def authorize_url(client_id: str, redirect_uri: str, state: str) -> str:
    return f"{AUTHORIZE_URL}?" + urlencode({
        "response_type": "code",
        "client_id": client_id,
        "scope": SCOPES,
        "redirect_uri": redirect_uri,
        "state": state,
        "prompt": "none",  # players who already approved the app go straight through
    })


def fetch_player(code: str, *, client_id: str, client_secret: str, redirect_uri: str, guild_id: str) -> Player:
    """Exchange a sign-in code and return the player. Raises NotAMember, or a requests error if Discord refuses."""
    with requests.Session() as session:
        session.headers["User-Agent"] = USER_AGENT
        response = session.post(
            f"{API}/oauth2/token",
            data={"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri},
            auth=(client_id, client_secret),
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        headers = {"Authorization": f"Bearer {response.json()['access_token']}"}

        response = session.get(f"{API}/users/@me", headers=headers, timeout=TIMEOUT)
        response.raise_for_status()
        user = response.json()

        response = session.get(f"{API}/users/@me/guilds/{guild_id}/member", headers=headers, timeout=TIMEOUT)
        if response.status_code == 404:
            raise NotAMember
        response.raise_for_status()
        return Player(id=int(user["id"]), name=display_name({**response.json(), "user": user}))
