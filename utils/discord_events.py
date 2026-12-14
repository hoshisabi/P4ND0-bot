"""Mirror Warhorn sessions as Discord scheduled events (one way: Warhorn -> Discord).

The functions here decide *what* to do; ``cogs/discord_events.py`` talks to Discord.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from utils.warhorn_api import parse_warhorn_dt

WARHORN_SLUG = "pandodnd"
SCHEDULE_URL = f"https://warhorn.net/events/{WARHORN_SLUG}/schedule"

# Discord requires an end time on external events; Warhorn sessions normally have one.
DEFAULT_SESSION_LENGTH = timedelta(hours=4)

# Discord's limits on scheduled event fields.
NAME_LIMIT = 100
LOCATION_LIMIT = 100
DESCRIPTION_LIMIT = 1000


@dataclass(frozen=True)
class EventFields:
    name: str
    description: str
    location: str
    start_time: datetime
    end_time: datetime


def session_url(session: dict) -> str:
    uuid = session.get("uuid")
    return f"{SCHEDULE_URL}/sessions/{uuid}" if uuid else SCHEDULE_URL


def session_times(session: dict) -> tuple[datetime, datetime]:
    start = parse_warhorn_dt(session["startsAt"])
    end = parse_warhorn_dt(session["endsAt"]) if session.get("endsAt") else None
    if end is None or end <= start:
        end = start + DEFAULT_SESSION_LENGTH
    return start, end


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def event_fields(session: dict) -> EventFields:
    """What the Discord event for a Warhorn session should say."""
    start, end = session_times(session)
    url = session_url(session)
    gm_signups = session.get("gmSignups") or []
    gm = gm_signups[0]["user"]["name"] if gm_signups else None

    lines = []
    if gm:
        lines.append(f"GM: {gm}")
    lines.append("")
    lines.append(
        "Clicking Interested only gets you a Discord reminder when the game starts. "
        "To get a seat, sign up on Warhorn:"
    )
    lines.append(url)
    description = "\n".join(lines).strip()

    location = url if len(url) <= LOCATION_LIMIT else SCHEDULE_URL
    return EventFields(
        name=_truncate(session["name"], NAME_LIMIT),
        description=_truncate(description, DESCRIPTION_LIMIT),
        location=location,
        start_time=start,
        end_time=end,
    )


def fields_differ(event, fields: EventFields) -> bool:
    """True if a Discord event (anything with the same attribute names) doesn't match ``fields``."""
    return (
        (event.name or "") != fields.name
        or (event.description or "").strip() != fields.description
        or (event.location or "") != fields.location
        or event.start_time != fields.start_time
        or event.end_time != fields.end_time
    )


def upcoming_sessions(sessions: list[dict], now: datetime) -> list[dict]:
    """Sessions that should have a Discord event: the ones that haven't started."""
    return [s for s in sessions if parse_warhorn_dt(s["startsAt"]) > now]


def cancelled_mappings(mappings: list[dict], sessions: list[dict], now: datetime) -> list[dict]:
    """Mapped sessions that haven't started but are no longer on Warhorn.

    ``sessions`` must cover every session that hasn't started yet, or this would
    report sessions that were only left out of the fetch.
    """
    on_warhorn = {s["id"] for s in sessions}
    return [
        m for m in mappings
        if m["warhorn_session_id"] not in on_warhorn and as_utc(m["starts_at"]) > now
    ]


def lifecycle_step(status: str, start: datetime, end: datetime, now: datetime) -> str | None:
    """What to do with an event whose session start may have passed.

    ``status`` is the Discord event status name: scheduled, active, completed or cancelled.
    Returns "start", "end", "delete", "forget" (the event is finished; drop our record),
    or None (nothing to do yet).
    """
    start, end = as_utc(start), as_utc(end)
    if status in ("completed", "ended", "cancelled", "canceled"):
        return "forget"
    if status == "scheduled":
        if now >= end:
            return "delete"
        if now >= start:
            return "start"
        return None
    if status == "active" and now >= end:
        return "end"
    return None


def interest_dm(event_name: str, start: datetime, url: str) -> str:
    unix_ts = int(as_utc(start).timestamp())
    return (
        f"Thanks for your interest in **{event_name}** (<t:{unix_ts}:F>)!\n"
        "Clicking Interested gets you a Discord reminder when it starts, but it doesn't save you a seat. "
        f"If you haven't signed up on Warhorn yet, you can do that here: {url}"
    )


def as_utc(value: datetime) -> datetime:
    """Treat naive datetimes (from MySQL) as UTC."""
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
