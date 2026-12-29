"""The web page link in /wishlist replies: on replies about your own list, not on ones about another player's."""

import asyncio
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cogs import sessions
from utils import wishlist_link
from utils.wishlist_format import WEB_LINK_NOTE, WISHLIST_WEB_URL

ENTRY = {"adventure": "Spider Hunt", "display_name": "Alice", "discord_user_id": 1, "top_rank": 1}
COG = next(v for v in vars(sessions).values() if isinstance(v, type) and hasattr(v, "wishlist_add"))


def _user(user_id, name):
    return SimpleNamespace(
        id=user_id, display_name=name, bot=False, guild_permissions=SimpleNamespace(administrator=True)
    )


ME, OTHER = _user(1, "Alice"), _user(2, "Bob")


@pytest.fixture
def run(monkeypatch):
    monkeypatch.delenv("WISHLIST_LINK_SECRET", raising=False)
    monkeypatch.setattr(sessions, "get_catalog", lambda: [])
    fakes = {
        "get_adventure_wishlist": lambda: [ENTRY],
        "get_adventure_wishlist_for_user": lambda user_id: [ENTRY],
        "get_recent_warhorn_sessions": lambda limit: [],
        "add_adventure_wishlist": lambda *args: True,
        "remove_adventure_wishlist": lambda *args: True,
        "set_adventure_wishlist_rank": lambda *args: ["Spider Hunt"],
    }
    for name, fake in fakes.items():
        monkeypatch.setattr(sessions.db, name, fake)

    def run(command, *, guild=SimpleNamespace(id=42), **kwargs):
        interaction = SimpleNamespace(user=ME, guild=guild, response=SimpleNamespace(send_message=AsyncMock()))
        asyncio.run(getattr(COG, command).callback(None, interaction, **kwargs))
        call = interaction.response.send_message.await_args
        assert call.kwargs["ephemeral"]
        embed = call.kwargs.get("embed")
        if embed is None:
            assert call.kwargs["suppress_embeds"]  # no link preview under the reply
        return embed.description if embed else call.args[0]

    return run


COMMANDS = [
    ("wishlist_add", {"adventure": "New Thing"}),
    ("wishlist_remove", {"adventure": "Spider Hunt"}),
    ("wishlist_top", {"adventure": "Spider Hunt"}),
    ("wishlist_list", {}),
]


@pytest.mark.parametrize("command, kwargs", [*COMMANDS, ("wishlist_browse", {})])
def test_link_on_your_own_list(run, command, kwargs):
    assert run(command, **kwargs).endswith(WEB_LINK_NOTE)


@pytest.mark.parametrize("command, kwargs", COMMANDS)
def test_no_link_when_managing_another_player(run, command, kwargs):
    assert WISHLIST_WEB_URL not in run(command, **kwargs, player=OTHER)


def test_no_link_on_the_all_players_list(run):
    assert WISHLIST_WEB_URL not in run("wishlist_list", all=True)


def test_link_when_the_wishlist_is_empty(run, monkeypatch):
    monkeypatch.setattr(sessions.db, "get_adventure_wishlist", lambda: [])
    assert run("wishlist_browse").endswith(WEB_LINK_NOTE)
    assert run("wishlist_add").endswith(WEB_LINK_NOTE)


def test_long_list_with_link_fits_in_an_embed(run, monkeypatch):
    rows = [{**ENTRY, "adventure": f"Adventure {n} " + "x" * 80, "top_rank": None} for n in range(100)]
    monkeypatch.setattr(sessions.db, "get_adventure_wishlist", lambda: rows)
    monkeypatch.setattr(sessions.db, "get_adventure_wishlist_for_user", lambda user_id: rows)
    for command in ("wishlist_browse", "wishlist_list"):
        body = run(command)
        assert len(body) <= 4096 and body.endswith(WEB_LINK_NOTE)


@pytest.mark.parametrize("is_admin", [False, True])
def test_help_links_the_page_and_fits_discord_limits(is_admin):
    from cogs.utility import Utility

    fields = {field.name: field.value for field in Utility._build_help_embed(is_admin=is_admin).fields}
    assert f"]({WISHLIST_WEB_URL})" in fields["Wishlist"]
    assert all(len(value) <= 1024 for value in fields.values())


SECRET = "s" * 40


def _claims(reply):
    token = re.search(r"/signin\?t=([\w.-]+)\)", reply).group(1)
    return wishlist_link.read_token(SECRET, token)


@pytest.mark.parametrize("command, kwargs", [*COMMANDS, ("wishlist_browse", {})])
def test_link_signs_in_the_person_who_ran_the_command(run, monkeypatch, command, kwargs):
    monkeypatch.setenv("WISHLIST_LINK_SECRET", SECRET)
    claims = _claims(run(command, **kwargs))
    assert (claims.user_id, claims.guild_id, claims.name) == (ME.id, 42, "Alice")


@pytest.mark.parametrize("command, kwargs", COMMANDS)
def test_no_sign_in_link_when_managing_another_player(run, monkeypatch, command, kwargs):
    monkeypatch.setenv("WISHLIST_LINK_SECRET", SECRET)
    assert "/signin" not in run(command, **kwargs, player=OTHER)


def test_plain_link_outside_a_server_or_with_a_short_secret(run, monkeypatch):
    monkeypatch.setenv("WISHLIST_LINK_SECRET", SECRET)
    assert run("wishlist_list", guild=None).endswith(WEB_LINK_NOTE)
    monkeypatch.setenv("WISHLIST_LINK_SECRET", "short")
    assert run("wishlist_list").endswith(WEB_LINK_NOTE)


def test_longest_sign_in_link_fits_in_an_embed(run, monkeypatch):
    monkeypatch.setenv("WISHLIST_LINK_SECRET", SECRET)
    monkeypatch.setattr(ME, "id", 2**63 - 1)
    monkeypatch.setattr(ME, "display_name", "\N{DRAGON}" * 32)
    rows = [{**ENTRY, "adventure": f"Adventure {n} " + "x" * 80, "top_rank": None} for n in range(100)]
    monkeypatch.setattr(sessions.db, "get_adventure_wishlist", lambda: rows)
    monkeypatch.setattr(sessions.db, "get_adventure_wishlist_for_user", lambda user_id: rows)
    for command in ("wishlist_browse", "wishlist_list"):
        body = run(command, guild=SimpleNamespace(id=2**63 - 1))
        assert len(body) <= 4096 and _claims(body).name == ME.display_name
