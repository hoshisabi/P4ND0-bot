import asyncio
from datetime import datetime
from unittest.mock import AsyncMock, patch

from cogs.announcements import EASTERN, Announcements

VTT = {"name": "Game table", "connectionUrl": "https://example.com/table"}
LINK = "[Game table](https://example.com/table)"


def session(vtts):
    return {
        "id": "1",
        "name": "Coldsnap",
        "startsAt": "2026-01-05T19:00:00-05:00",
        "virtualTableTops": vtts,
    }


def fields(vtts):
    embed = Announcements._session_embed(None, session(vtts))
    return {f.name: f.value for f in embed.fields}


def reminder(vtts):
    channel = AsyncMock()
    now = datetime(2026, 1, 5, 18, 0, tzinfo=EASTERN)
    with patch("cogs.announcements.db") as db:
        db.has_announcement_fired.return_value = False
        asyncio.run(Announcements._check_session_reminders(None, now, channel, session(vtts)))
    return channel.send.await_args.args[0]


def test_session_embed_links_the_game_table():
    assert fields([VTT])["Where"] == LINK


def test_session_embed_without_game_table_has_no_where_field():
    assert "Where" not in fields([])


def test_reminder_links_the_game_table():
    assert reminder([VTT]).endswith(f"**Where:** {LINK}")


def test_reminder_without_game_table_has_no_where_line():
    assert "Where" not in reminder([])


def test_abilities_text_links_the_wishlist_page_and_fits_an_embed_field():
    from cogs.announcements import ABILITIES_TEXT
    from utils.wishlist_format import WISHLIST_WEB_URL

    assert f"]({WISHLIST_WEB_URL})" in ABILITIES_TEXT
    assert len(ABILITIES_TEXT) <= 1024
