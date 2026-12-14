"""Runs DiscordEvents._sync against a fake guild and an in-memory stand-in for the DB tables."""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import discord
import pytest

from cogs import discord_events as cog_module
from utils import discord_events as de

GUILD_ID = 42


class FakeUser:
    def __init__(self, user_id, *, bot=False, dms_open=True):
        self.id = user_id
        self.bot = bot
        self.dms_open = dms_open
        self.sent = []

    async def send(self, message):
        if not self.dms_open:
            raise discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Cannot send messages")
        self.sent.append(message)


class FakeEvent:
    def __init__(self, guild, event_id, **fields):
        self.guild = guild
        self.id = event_id
        self.status = discord.EventStatus.scheduled
        self.interested = []
        self.edits = 0
        for key, value in fields.items():
            setattr(self, key, value)

    async def edit(self, **fields):
        self.edits += 1
        for key in ("name", "description", "location", "start_time", "end_time"):
            setattr(self, key, fields[key])
        return self

    async def start(self, reason=None):
        self.status = discord.EventStatus.active

    async def end(self, reason=None):
        self.status = discord.EventStatus.completed

    async def delete(self, reason=None):
        self.guild.events.pop(self.id)

    async def users(self, limit=None):
        for user in self.interested:
            yield user


class FakeGuild:
    def __init__(self):
        self.id = GUILD_ID
        self.events = {}
        self._next_id = 1000

    def get_scheduled_event(self, event_id):
        return self.events.get(event_id)

    async def fetch_scheduled_event(self, event_id):
        raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown event")

    async def create_scheduled_event(self, *, entity_type, privacy_level, reason, **fields):
        self._next_id += 1
        event = FakeEvent(self, self._next_id, **fields)
        self.events[event.id] = event
        return event


class FakeDB:
    def __init__(self):
        self.events = {}
        self.dms = {}

    def install(self, monkeypatch):
        monkeypatch.setattr(cog_module.db, "record_warhorn_sessions", lambda nodes: None)
        monkeypatch.setattr(cog_module.db, "get_discord_events", lambda: [dict(r) for r in self.events.values()])
        monkeypatch.setattr(cog_module.db, "get_discord_event_by_event_id", self.by_event_id)
        monkeypatch.setattr(cog_module.db, "save_discord_event", self.save)
        monkeypatch.setattr(cog_module.db, "remove_discord_event", self.remove)
        monkeypatch.setattr(cog_module.db, "claim_interest_dm", self.claim)
        monkeypatch.setattr(cog_module.db, "set_interest_dm_delivered", self.delivered)

    def by_event_id(self, event_id):
        return next((dict(r) for r in self.events.values() if r["discord_event_id"] == event_id), None)

    def save(self, **row):
        # MySQL hands TIMESTAMPs back as naive UTC.
        row["starts_at"] = row["starts_at"].astimezone(timezone.utc).replace(tzinfo=None)
        row["ends_at"] = row["ends_at"].astimezone(timezone.utc).replace(tzinfo=None)
        self.events[row["warhorn_session_id"]] = row

    def remove(self, session_id):
        row = self.events.pop(session_id, None)
        if row:
            self.dms = {k: v for k, v in self.dms.items() if k[0] != row["discord_event_id"]}

    def claim(self, event_id, user_id):
        if (event_id, user_id) in self.dms:
            return False
        self.dms[(event_id, user_id)] = None
        return True

    def delivered(self, event_id, user_id, delivered):
        self.dms[(event_id, user_id)] = delivered


def _iso(dt):
    return dt.isoformat().replace("+00:00", "Z")


def _session(session_id, starts_at, name="Kingdom of Ice"):
    return {
        "id": session_id,
        "uuid": f"uuid-{session_id}",
        "name": name,
        "startsAt": _iso(starts_at),
        "endsAt": _iso(starts_at + timedelta(hours=2)),
        "gmSignups": [{"user": {"name": "Dan"}}],
    }


@pytest.fixture
def harness(monkeypatch):
    fake_db = FakeDB()
    fake_db.install(monkeypatch)
    guild = FakeGuild()
    state = SimpleNamespace(now=datetime(2026, 12, 14, 18, 0, tzinfo=timezone.utc), sessions=[])

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return state.now

    monkeypatch.setattr(cog_module, "datetime", FakeDatetime)

    cog = cog_module.DiscordEvents.__new__(cog_module.DiscordEvents)
    cog.bot = SimpleNamespace(get_guild=lambda guild_id: guild if guild_id == GUILD_ID else None)
    cog.guild_id = GUILD_ID
    cog.warhorn_client = SimpleNamespace(
        get_event_sessions=lambda slug, starts_after: {"data": {"eventSessions": {"nodes": list(state.sessions)}}}
    )

    def sync():
        asyncio.run(cog._sync())

    return SimpleNamespace(cog=cog, guild=guild, db=fake_db, state=state, sync=sync)


def test_creates_one_event_per_upcoming_session_and_is_idempotent(harness):
    start = harness.state.now + timedelta(days=1)
    harness.state.sessions = [_session("a", start), _session("b", start + timedelta(days=7))]

    harness.sync()
    harness.sync()

    assert len(harness.guild.events) == 2
    assert set(harness.db.events) == {"a", "b"}
    assert all(event.edits == 0 for event in harness.guild.events.values())


def test_rescheduled_session_updates_its_event(harness):
    start = harness.state.now + timedelta(days=1)
    harness.state.sessions = [_session("a", start)]
    harness.sync()

    harness.state.sessions = [_session("a", start + timedelta(hours=1), name="Kingdom of Ice (moved)")]
    harness.sync()

    (event,) = harness.guild.events.values()
    assert event.edits == 1
    assert event.start_time == start + timedelta(hours=1)
    assert event.name == "Kingdom of Ice (moved)"
    assert harness.db.events["a"]["starts_at"] == (start + timedelta(hours=1)).replace(tzinfo=None)


def test_session_removed_from_warhorn_deletes_its_event(harness):
    harness.state.sessions = [_session("a", harness.state.now + timedelta(days=1))]
    harness.sync()

    harness.state.sessions = []
    harness.sync()

    assert harness.guild.events == {}
    assert harness.db.events == {}


def test_failed_warhorn_fetch_leaves_events_alone(harness):
    harness.state.sessions = [_session("a", harness.state.now + timedelta(days=1))]
    harness.sync()

    harness.cog.warhorn_client = SimpleNamespace(get_event_sessions=lambda slug, starts_after: {"errors": ["boom"]})
    harness.sync()

    assert len(harness.guild.events) == 1
    assert set(harness.db.events) == {"a"}


def test_event_starts_then_ends_and_is_forgotten(harness):
    start = harness.state.now + timedelta(minutes=30)
    harness.state.sessions = [_session("a", start)]
    harness.sync()
    (event,) = harness.guild.events.values()

    harness.state.now = start + timedelta(minutes=3)  # Warhorn still lists it (lookback window)
    harness.sync()
    assert event.status is discord.EventStatus.active
    assert "a" in harness.db.events

    harness.state.now = start + timedelta(hours=2, minutes=3)
    harness.state.sessions = []  # now outside the lookback window
    harness.sync()
    assert event.status is discord.EventStatus.completed
    assert harness.db.events == {}


def test_manually_deleted_event_is_recreated(harness):
    harness.state.sessions = [_session("a", harness.state.now + timedelta(days=1))]
    harness.sync()
    harness.guild.events.clear()

    harness.sync()

    assert len(harness.guild.events) == 1
    (event_id,) = harness.guild.events
    assert harness.db.events["a"]["discord_event_id"] == event_id


def test_interested_users_get_one_dm_each(harness):
    harness.state.sessions = [_session("a", harness.state.now + timedelta(days=1))]
    harness.sync()
    (event,) = harness.guild.events.values()

    player, closed, bot = FakeUser(1), FakeUser(2, dms_open=False), FakeUser(3, bot=True)
    event.interested = [player, closed, bot]

    # The listener and the catch-up loop both see the same click.
    asyncio.run(harness.cog.on_scheduled_event_user_add(event, player))
    harness.sync()
    harness.sync()

    assert len(player.sent) == 1
    assert "uuid-a" in player.sent[0]
    assert bot.sent == [] and closed.sent == []
    assert harness.db.dms == {(event.id, 1): True, (event.id, 2): False}


def test_no_interest_dm_once_the_event_has_started(harness):
    harness.state.sessions = [_session("a", harness.state.now + timedelta(days=1))]
    harness.sync()
    (event,) = harness.guild.events.values()
    event.status = discord.EventStatus.active
    player = FakeUser(1)

    asyncio.run(harness.cog.on_scheduled_event_user_add(event, player))

    assert player.sent == []
