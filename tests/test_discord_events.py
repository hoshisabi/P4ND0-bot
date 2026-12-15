from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from utils import discord_events as de

NOW = datetime(2026, 12, 14, 18, 0, tzinfo=timezone.utc)


def _session(**overrides):
    session = {
        "id": "s1",
        "uuid": "abc-123",
        "name": "DDAL07-02 The Kingdom of Ice",
        "startsAt": "2026-12-15T00:00:00Z",
        "endsAt": "2026-12-15T02:00:00Z",
        "gmSignups": [{"user": {"name": "Dan"}}],
    }
    session.update(overrides)
    return session


def test_event_fields_link_to_the_warhorn_session():
    fields = de.event_fields(_session())
    url = "https://warhorn.net/events/pandodnd/schedule/sessions/abc-123"
    assert fields.location == url
    assert url in fields.description
    assert "GM: Dan" in fields.description
    assert "sign up on Warhorn" in fields.description
    assert fields.start_time == datetime(2026, 12, 15, 0, 0, tzinfo=timezone.utc)
    assert fields.end_time == datetime(2026, 12, 15, 2, 0, tzinfo=timezone.utc)


def test_event_fields_without_uuid_or_gm():
    fields = de.event_fields(_session(uuid=None, gmSignups=[]))
    assert fields.location == de.SCHEDULE_URL
    assert "GM:" not in fields.description


def test_missing_end_time_uses_default_length():
    fields = de.event_fields(_session(endsAt=None))
    assert fields.end_time - fields.start_time == de.DEFAULT_SESSION_LENGTH


def test_long_names_are_cut_to_discords_limit():
    fields = de.event_fields(_session(name="x" * 150))
    assert len(fields.name) == de.NAME_LIMIT
    assert fields.name.endswith("…")


def test_fields_differ_only_when_something_changed():
    fields = de.event_fields(_session())
    event = SimpleNamespace(
        name=fields.name,
        description=fields.description + "\n",  # Discord may trim trailing whitespace
        location=fields.location,
        start_time=fields.start_time,
        end_time=fields.end_time,
    )
    assert not de.fields_differ(event, fields)
    event.start_time += timedelta(hours=1)
    assert de.fields_differ(event, fields)


def test_upcoming_sessions_excludes_started_ones():
    started = _session(id="old", startsAt="2026-12-14T17:00:00Z")
    upcoming = _session(id="new")
    assert de.upcoming_sessions([started, upcoming], NOW) == [upcoming]


def test_cancelled_mappings_only_counts_future_sessions_missing_from_warhorn():
    naive = lambda dt: dt.replace(tzinfo=None)  # rows from MySQL are naive UTC
    mappings = [
        {"warhorn_session_id": "still-there", "starts_at": naive(NOW + timedelta(days=1))},
        {"warhorn_session_id": "gone", "starts_at": naive(NOW + timedelta(days=2))},
        {"warhorn_session_id": "started", "starts_at": naive(NOW - timedelta(hours=1))},
    ]
    sessions = [_session(id="still-there")]
    assert [m["warhorn_session_id"] for m in de.cancelled_mappings(mappings, sessions, NOW)] == ["gone"]


def test_lifecycle_steps():
    start, end = NOW - timedelta(minutes=5), NOW + timedelta(hours=2)
    assert de.lifecycle_step("scheduled", start + timedelta(hours=1), end, NOW) is None
    assert de.lifecycle_step("scheduled", start, end, NOW) == "start"
    assert de.lifecycle_step("active", start, end, NOW) is None
    assert de.lifecycle_step("active", start, NOW, NOW) == "end"
    assert de.lifecycle_step("scheduled", start, NOW, NOW) == "delete"
    assert de.lifecycle_step("completed", start, end, NOW) == "forget"
    assert de.lifecycle_step("canceled", start, end, NOW) == "forget"


def test_interest_dm_points_at_warhorn():
    message = de.interest_dm("Kingdom of Ice", NOW.replace(tzinfo=None), "https://warhorn.net/x")
    assert f"<t:{int(NOW.timestamp())}:F>" in message
    assert "doesn't save you a seat" in message
    assert "https://warhorn.net/x" in message
