"""Mirror upcoming Warhorn sessions as Discord scheduled events, and DM people who click Interested.

One way only: Warhorn is the source; edits made to these events in Discord are overwritten.
Off unless ``EVENTS_GUILD_ID`` is set in ``.env``.
"""

import asyncio
import os
from datetime import datetime, timedelta, timezone

import discord
from discord.ext import commands, tasks

from utils import db
from utils import discord_events as de
from utils.log import log
from utils.warhorn_api import WarhornClient

WARHORN_API_ENDPOINT = "https://warhorn.net/graphql"
# Fetch sessions that started up to this long ago too, so in-progress ones aren't mistaken for cancelled.
FETCH_LOOKBACK = timedelta(hours=12)
AUDIT_REASON = "Mirrored from Warhorn"


class DiscordEvents(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.warhorn_client = WarhornClient(WARHORN_API_ENDPOINT, os.getenv("WARHORN_APPLICATION_TOKEN"))
        guild_id = os.getenv("EVENTS_GUILD_ID")
        self.guild_id = int(guild_id) if guild_id else None
        if self.guild_id:
            self.sync_events.start()
        else:
            log("[Events] EVENTS_GUILD_ID not set; Warhorn sessions won't be mirrored as Discord events.")

    def cog_unload(self):
        self.sync_events.cancel()

    # --- Sync loop ---

    @tasks.loop(minutes=5)
    async def sync_events(self):
        try:
            await self._sync()
        except Exception as e:
            log(f"[Events] Sync failed: {e!r}")

    @sync_events.before_loop
    async def before_sync_events(self):
        await self.bot.wait_until_ready()

    async def _sync(self):
        guild = self.bot.get_guild(self.guild_id)
        if guild is None:
            log(f"[Events] Bot is not in guild {self.guild_id}; skipping sync.")
            return

        now = datetime.now(timezone.utc)
        try:
            result = await asyncio.to_thread(
                self.warhorn_client.get_event_sessions, de.WARHORN_SLUG, starts_after=now - FETCH_LOOKBACK
            )
            sessions = result["data"]["eventSessions"]["nodes"]
        except Exception as e:
            # Without a complete session list, a missing session can't be told apart from a cancelled one.
            log(f"[Events] Warhorn fetch failed; skipping sync: {e!r}")
            return
        db.record_warhorn_sessions(sessions)

        mappings = {m["warhorn_session_id"]: m for m in db.get_discord_events() if m["guild_id"] == guild.id}

        for mapping in de.cancelled_mappings(list(mappings.values()), sessions, now):
            event = await self._get_event(guild, mapping["discord_event_id"])
            if event is not None:
                await event.delete(reason="Session is no longer on Warhorn")
            db.remove_discord_event(mapping["warhorn_session_id"])
            mappings.pop(mapping["warhorn_session_id"], None)
            log(f"[Events] Removed event for cancelled session {mapping['session_name']!r}.")

        for session in de.upcoming_sessions(sessions, now):
            mapping = await self._sync_session(guild, session, mappings.get(session["id"]))
            if mapping:
                mappings[session["id"]] = mapping

        for mapping in list(mappings.values()):
            await self._advance(guild, mapping, now)

        for mapping in mappings.values():
            event = await self._get_event(guild, mapping["discord_event_id"])
            if event is None or event.status is not discord.EventStatus.scheduled:
                continue
            async for user in event.users(limit=None):
                await self._send_interest_dm(user, mapping)

    async def _sync_session(self, guild: discord.Guild, session: dict, mapping: dict | None) -> dict | None:
        """Create or update the event for an upcoming session. Returns the mapping row as stored."""
        fields = de.event_fields(session)
        event = await self._get_event(guild, mapping["discord_event_id"]) if mapping else None

        if event is None:
            event = await guild.create_scheduled_event(
                name=fields.name,
                description=fields.description,
                start_time=fields.start_time,
                end_time=fields.end_time,
                entity_type=discord.EntityType.external,
                location=fields.location,
                privacy_level=discord.PrivacyLevel.guild_only,
                reason=AUDIT_REASON,
            )
            log(f"[Events] Created event {event.id} for {session['name']!r}.")
        elif event.status is discord.EventStatus.scheduled and de.fields_differ(event, fields):
            event = await event.edit(
                name=fields.name,
                description=fields.description,
                start_time=fields.start_time,
                end_time=fields.end_time,
                entity_type=discord.EntityType.external,
                location=fields.location,
                reason=AUDIT_REASON,
            )
            log(f"[Events] Updated event {event.id} for {session['name']!r}.")
        elif mapping and _mapping_current(mapping, session, fields):
            return mapping

        row = {
            "warhorn_session_id": session["id"],
            "guild_id": guild.id,
            "discord_event_id": event.id,
            "session_name": session["name"],
            "warhorn_url": de.session_url(session),
            "starts_at": fields.start_time,
            "ends_at": fields.end_time,
        }
        db.save_discord_event(**row)
        return row

    async def _advance(self, guild: discord.Guild, mapping: dict, now: datetime) -> None:
        """Start, end or clean up the event once its session's start time has passed."""
        event = await self._get_event(guild, mapping["discord_event_id"])
        if event is None:
            if de.as_utc(mapping["starts_at"]) <= now:
                db.remove_discord_event(mapping["warhorn_session_id"])
            return

        step = de.lifecycle_step(event.status.name, mapping["starts_at"], mapping["ends_at"], now)
        if step == "start":
            # Starting it is what sends Discord's reminder to everyone who clicked Interested.
            await event.start(reason=AUDIT_REASON)
            log(f"[Events] Started event for {mapping['session_name']!r}.")
            return
        if step == "end":
            await event.end(reason=AUDIT_REASON)
            log(f"[Events] Ended event for {mapping['session_name']!r}.")
        elif step == "delete":
            await event.delete(reason=AUDIT_REASON)
            log(f"[Events] Deleted past event for {mapping['session_name']!r}.")
        if step in ("end", "delete", "forget"):
            db.remove_discord_event(mapping["warhorn_session_id"])

    async def _get_event(self, guild: discord.Guild, event_id: int) -> discord.ScheduledEvent | None:
        event = guild.get_scheduled_event(event_id)
        if event is not None:
            return event
        try:
            return await guild.fetch_scheduled_event(event_id)
        except discord.NotFound:
            return None

    # --- Interested DMs ---

    @commands.Cog.listener()
    async def on_scheduled_event_user_add(self, event: discord.ScheduledEvent, user: discord.User):
        if event.status is not discord.EventStatus.scheduled:
            return
        try:
            mapping = db.get_discord_event_by_event_id(event.id)
            if mapping:
                await self._send_interest_dm(user, mapping)
        except Exception as e:
            log(f"[Events] Interested DM for event {event.id} failed: {e!r}")

    async def _send_interest_dm(self, user: discord.abc.User, mapping: dict) -> None:
        if user.bot:
            return
        event_id = mapping["discord_event_id"]
        if not db.claim_interest_dm(event_id, user.id):
            return
        message = de.interest_dm(mapping["session_name"], mapping["starts_at"], mapping["warhorn_url"])
        try:
            await user.send(message)
            delivered = True
            log(f"[Events] Sent Interested DM to {user} for {mapping['session_name']!r}.")
        except discord.HTTPException as e:  # Forbidden when they don't accept DMs from server members
            delivered = False
            log(f"[Events] Could not DM {user} about {mapping['session_name']!r}: {e!r}")
        db.set_interest_dm_delivered(event_id, user.id, delivered)


def _mapping_current(mapping: dict, session: dict, fields: de.EventFields) -> bool:
    """True if the stored row already matches the session, so there's nothing to save."""
    return (
        mapping["session_name"] == session["name"]
        and mapping["warhorn_url"] == de.session_url(session)
        and de.as_utc(mapping["starts_at"]) == fields.start_time
        and de.as_utc(mapping["ends_at"]) == fields.end_time
    )


async def setup(bot):
    await bot.add_cog(DiscordEvents(bot))
