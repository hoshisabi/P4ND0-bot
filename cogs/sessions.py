import asyncio
import os
from zoneinfo import ZoneInfo

import discord
from discord.ext import commands, tasks
from discord import app_commands

from utils import db
from utils.adventure_catalog import (
    fetch_catalog,
    find_matching_name,
    get_catalog,
    load_prepped_names,
    mark_prepped,
    resolve_adventure_name,
    set_catalog,
    suggest_adventures,
)
from utils.log import log
from utils.rewards import (
    adventure_code,
    game_night,
    parse_downtime,
    parse_gold_and_items,
    parse_streaming,
    same_adventure,
)
from utils.session_format import build_gotime_embed
from utils.warhorn_api import (
    WarhornClient,
    find_current_session,
    parse_warhorn_dt,
)
from utils.wishlist_format import (
    build_browse_catalog,
    build_player_wishlists,
    build_wishlist_catalog,
    format_browse_catalog,
    format_player_wishlists,
    format_top_change,
    format_trim_result,
    format_user_wishlist,
    match_wishlist_adventure,
    plan_wishlist_trim,
    resolve_wishlist_number,
)
from utils.wishlist_link import web_link_note

WARHORN_SLUG = "pandodnd"
WARHORN_API_ENDPOINT = "https://warhorn.net/graphql"
DAN_TEXT_CHANNEL_ID = 701628514004238416
DAN_SESSION_LOGS_CHANNEL_ID = 1324201074382344213
REWARDS_STATIC = "10 downtime, level if you want it"
DEFAULT_STREAMING = "2 hours streaming"
EASTERN = ZoneInfo("America/New_York")


def _wishlist_browse_embed(link_note: str, *, include_requesters: bool = False) -> discord.Embed | None:
    catalog = _wishlist_browse_catalog()
    if not catalog:
        return None

    body = format_browse_catalog(catalog, include_requesters=include_requesters)
    if len(body) > 3500:  # leaves room for the link under Discord's 4096 limit
        body = body[:3497] + "..."

    embed = discord.Embed(
        title="Adventure Wishlist",
        description=f"{body}\n\n{link_note}",
        color=discord.Color.gold(),
    )
    embed.set_footer(
        text="Use /wishlist add number:N to join a request or pick a recent session, or adventure:... for something new."
    )
    return embed


def _wishlist_browse_catalog() -> list[dict]:
    return build_browse_catalog(db.get_adventure_wishlist(), db.get_recent_warhorn_sessions(limit=8))


def _known_adventure_names(catalog: list[dict]) -> list[str]:
    return [item["adventure"] for item in catalog]


def _recent_session_choices() -> list[tuple[str, str]]:
    recent = []
    for session in db.get_recent_warhorn_sessions(limit=8):
        played = parse_warhorn_dt(session["startsAt"]).astimezone(EASTERN)
        recent.append((session["name"], f"{played:%b} {played.day}"))
    return recent


def _choices(pairs: list[tuple[str, str]]) -> list[app_commands.Choice[str]]:
    return [app_commands.Choice(name=label, value=value) for label, value in pairs]


class RewardRecipientsView(discord.ui.View):
    """Under the private /rewards reply: change who the saved record lists, without touching the posts."""

    def __init__(self, reward_id: int, recipient_ids: list[int], dm_user_id: int, others: list[dict]):
        super().__init__(timeout=840)  # the reply can't be edited after 15 minutes
        self.reward_id = reward_id
        self.dm_user_id = dm_user_id
        self.others = others
        self.picker = discord.ui.UserSelect(
            placeholder="Who received rewards?",
            min_values=0,
            max_values=25,
            default_values=[
                discord.SelectDefaultValue(id=user_id, type=discord.SelectDefaultValueType.user)
                for user_id in recipient_ids[:25]
            ],
        )
        self.picker.callback = self.save_recipients
        self.add_item(self.picker)
        if others:
            names = ", ".join(other["adventure"] for other in others)
            button = discord.ui.Button(label=f"Replace {names}"[:80], style=discord.ButtonStyle.secondary)
            button.callback = self.replace_others
            self.replace_button = button
            self.add_item(button)

    async def save_recipients(self, interaction: discord.Interaction):
        people = [
            {"discord_user_id": user.id, "player_name": user.display_name}
            for user in self.picker.values
            if not user.bot and user.id != self.dm_user_id
        ]
        try:
            db.set_reward_recipients(self.reward_id, people)
        except Exception as e:
            log(f"[Sessions] Could not save reward recipients for {self.reward_id}: {e}")
            await interaction.response.send_message("⚠️ The recipient list was **not saved**. Try again.", ephemeral=True)
            return
        names = ", ".join(person["player_name"] for person in people) or "nobody"
        await interaction.response.send_message(f"Saved recipients: {names}.", ephemeral=True)

    async def replace_others(self, interaction: discord.Interaction):
        try:
            db.supersede_session_rewards([other["id"] for other in self.others], self.reward_id)
        except Exception as e:
            log(f"[Sessions] Could not replace earlier rewards with {self.reward_id}: {e}")
            await interaction.response.send_message("⚠️ The earlier rewards were **not replaced**. Try again.", ephemeral=True)
            return
        self.remove_item(self.replace_button)
        await interaction.response.edit_message(view=self)
        await interaction.followup.send("Marked the earlier rewards as replaced.", ephemeral=True)


class Sessions(commands.Cog):
    wishlist_group = app_commands.Group(
        name="wishlist",
        description="Request adventures you'd like the GM to run someday.",
    )
    def __init__(self, bot):
        self.bot = bot
        self.warhorn_client = WarhornClient(WARHORN_API_ENDPOINT, os.getenv("WARHORN_APPLICATION_TOKEN"))
        self.refresh_adventure_catalog.start()

    def cog_unload(self):
        self.refresh_adventure_catalog.cancel()

    @tasks.loop(hours=24)
    async def refresh_adventure_catalog(self):
        try:
            entries = await asyncio.to_thread(fetch_catalog)
        except Exception as e:
            log(f"[Sessions] Adventure catalog fetch failed, keeping {len(get_catalog())} cached entries: {e}")
            return
        try:
            prepped = mark_prepped(entries, load_prepped_names())
        except Exception as e:
            log(f"[Sessions] Could not read prepped adventures: {e}")
            prepped = 0
        set_catalog(entries)
        log(f"[Sessions] Loaded {len(entries)} adventures from the catalog ({prepped} prepped).")

    async def wishlist_adventure_autocomplete(self, interaction: discord.Interaction, current: str):
        wishlist_names = [item["adventure"] for item in build_wishlist_catalog(db.get_adventure_wishlist())]
        return _choices(suggest_adventures(
            current,
            wishlist_names=wishlist_names,
            recent=_recent_session_choices(),
            catalog=get_catalog(),
        ))

    @staticmethod
    def _autocomplete_target_id(interaction: discord.Interaction) -> int:
        """Whose list to suggest from: the ``player`` option for admins, otherwise the caller."""
        target_id = getattr(interaction.namespace.player, "id", None) or interaction.user.id
        is_admin = bool(interaction.guild and interaction.user.guild_permissions.administrator)
        return target_id if is_admin else interaction.user.id

    async def remove_adventure_autocomplete(self, interaction: discord.Interaction, current: str):
        names = [entry["adventure"] for entry in db.get_adventure_wishlist_for_user(self._autocomplete_target_id(interaction))]
        return _choices(suggest_adventures(current, wishlist_names=names, recent=[], catalog=[], wishlist_label=""))

    async def top_adventure_autocomplete(self, interaction: discord.Interaction, current: str):
        """The player's own requests (Top 3 first, labeled with their rank), then catalog adventures to add."""
        entries = db.get_adventure_wishlist_for_user(self._autocomplete_target_id(interaction))
        ranks = {entry["adventure"]: entry.get("top_rank") for entry in entries}
        names = sorted(ranks, key=lambda name: (ranks[name] or 9, name.casefold()))
        pairs = suggest_adventures(current, wishlist_names=names, recent=[], catalog=get_catalog(), wishlist_label="")
        return [
            app_commands.Choice(name=(f"#{ranks[value]} · {value}" if ranks.get(value) else label)[:100], value=value)
            for label, value in pairs
        ]

    async def _get_channel(self, channel_id: int):
        channel = self.bot.get_channel(channel_id)
        if not channel:
            channel = await self.bot.fetch_channel(channel_id)
        return channel

    def _warhorn_current_session_name(self) -> str | None:
        try:
            result = self.warhorn_client.get_sessions_for_gotime(WARHORN_SLUG)
            nodes = result.get("data", {}).get("eventSessions", {}).get("nodes", [])
        except Exception as e:
            log(f"[Sessions] Warhorn fetch failed: {e}")
            return None

        if not nodes:
            return None

        session = find_current_session(nodes)
        return session.get("name") if session else None

    def _derive_adventure_name(self, rewards_session: dict | None = None) -> str | None:
        session = rewards_session if rewards_session is not None else db.get_rewards_session()
        if session and session.get("session_name"):
            return session["session_name"]
        return self._warhorn_current_session_name()

    @staticmethod
    def _format_participant_mentions(participant_ids: list[int]) -> str:
        if not participant_ids:
            return ""
        return " ".join(f"<@{user_id}>" for user_id in participant_ids)

    @staticmethod
    def _format_rewards_message(
        rewards: str,
        adventure: str | None,
        streaming: str,
        *,
        participant_ids: list[int] | None = None,
    ) -> str:
        rewards = rewards.strip()
        if REWARDS_STATIC in rewards:
            message = rewards
        elif not adventure:
            raise ValueError("no_adventure")
        else:
            message = f"{adventure}, {REWARDS_STATIC}, {streaming}, {rewards}"

        mentions = Sessions._format_participant_mentions(participant_ids or [])
        if mentions:
            message = f"{message}\n{mentions}"
        return message

    def _fetch_current_warhorn_session(self) -> tuple[dict | None, str | None]:
        try:
            result = self.warhorn_client.get_sessions_for_gotime(WARHORN_SLUG)
            nodes = result.get("data", {}).get("eventSessions", {}).get("nodes", [])
        except Exception as e:
            return None, f"Failed to fetch Warhorn sessions: {e}"

        if not nodes:
            return None, "No Warhorn sessions found for today."

        db.record_warhorn_sessions(nodes)

        session = find_current_session(nodes)
        if not session:
            return None, "Could not determine the current Warhorn session."

        return session, None

    @staticmethod
    def _collect_voice_players(voice_channel) -> list[dict]:
        player_data = []
        for member in voice_channel.members:
            if member.bot:
                continue
            selection = db.get_character_selection(member.id)
            player_data.append({
                "user_id": member.id,
                "display_name": member.display_name,
                "character_url": selection["character_url"] if selection else None,
                "character_name": selection["character_name"] if selection else None,
            })
        return player_data

    async def _run_gotime(self, interaction: discord.Interaction, *, preview: bool):
        if not interaction.user.voice or not interaction.user.voice.channel:
            await interaction.followup.send("You need to be in a voice channel to run this.", ephemeral=True)
            return

        voice_channel = interaction.user.voice.channel
        player_data = self._collect_voice_players(voice_channel)

        if not player_data:
            await interaction.followup.send("No players found in your voice channel.", ephemeral=True)
            return

        if not preview:
            cleared = db.clear_stale_session_selections()
            if cleared:
                log(f"[Sessions] Cleared {cleared} stale character selection(s) from prior sessions.")

        session, error = self._fetch_current_warhorn_session()
        if error:
            await interaction.followup.send(error, ephemeral=True)
            return

        if not preview:
            starts_at = parse_warhorn_dt(session["startsAt"])
            session_db_id = db.upsert_session(
                session["id"],
                session["name"],
                starts_at,
                voice_channel.id,
                interaction.user.id,
            )
            for player in player_data:
                db.upsert_session_player(
                    session_db_id,
                    player["user_id"],
                    player["display_name"],
                    player["character_url"],
                    player["character_name"],
                )

        embed = build_gotime_embed(session, player_data, preview=preview)
        await interaction.followup.send(embed=embed, ephemeral=True)

    @wishlist_group.command(name="browse", description="View adventures others have requested, numbered for easy joining.")
    async def wishlist_browse(self, interaction: discord.Interaction):
        is_admin = bool(interaction.user.guild_permissions.administrator)
        link_note = web_link_note(interaction.user, interaction.guild)
        embed = _wishlist_browse_embed(link_note, include_requesters=is_admin)
        if not embed:
            await interaction.response.send_message(
                "No adventures on the wishlist yet. Use `/wishlist add adventure:...` to request one.\n"
                + link_note,
                ephemeral=True,
                suppress_embeds=True,
            )
            return
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @wishlist_group.command(name="add", description="Add an adventure to the wishlist.")
    @app_commands.describe(
        adventure="Adventure name or code; pick a suggestion or type your own",
        number="Join an existing request by number from /wishlist browse",
        player="Another player to add for (admin only)",
    )
    @app_commands.autocomplete(adventure=wishlist_adventure_autocomplete)
    async def wishlist_add(
        self,
        interaction: discord.Interaction,
        adventure: str | None = None,
        number: int | None = None,
        player: discord.Member | None = None,
    ):
        if adventure and number is not None:
            await interaction.response.send_message(
                "Provide either `adventure` or `number`, not both.",
                ephemeral=True,
            )
            return

        if adventure is None and number is None:
            is_admin = bool(interaction.user.guild_permissions.administrator)
            link_note = web_link_note(interaction.user, interaction.guild)
            embed = _wishlist_browse_embed(link_note, include_requesters=is_admin)
            if not embed:
                await interaction.response.send_message(
                    "No adventures on the wishlist yet. Use `/wishlist add adventure:...` to request one.\n"
                    + link_note,
                    ephemeral=True,
                    suppress_embeds=True,
                )
                return
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return

        catalog = _wishlist_browse_catalog()
        if number is not None:
            resolved = resolve_wishlist_number(catalog, number)
            if not resolved:
                await interaction.response.send_message(
                    f"Invalid number. Use `/wishlist browse` to see options 1–{len(catalog)}.",
                    ephemeral=True,
                )
                return
            adventure = resolved
        else:
            adventure = adventure.strip()
            if not adventure:
                await interaction.response.send_message("Please provide an adventure name.", ephemeral=True)
                return
        typed = adventure if number is None else None
        adventure = resolve_adventure_name(adventure, _known_adventure_names(catalog), get_catalog())

        if player and player.id != interaction.user.id:
            if not interaction.user.guild_permissions.administrator:
                await interaction.response.send_message(
                    "Only admins can manage another player's wishlist entry.",
                    ephemeral=True,
                )
                return

        if player and player.bot:
            await interaction.response.send_message("Bots can't be wishlisted.", ephemeral=True)
            return

        target = player or interaction.user
        added_by_other = target.id != interaction.user.id

        target_names = [entry["adventure"] for entry in db.get_adventure_wishlist_for_user(target.id)]
        existing = find_matching_name(adventure, target_names, get_catalog())
        newly_added = not existing and db.add_adventure_wishlist(
            target.id,
            adventure,
            target.display_name,
            interaction.user.id,
        )

        if not newly_added:
            await interaction.response.send_message(
                f"{target.display_name} already wishlisted **{existing or adventure}**.",
                ephemeral=True,
            )
            return

        rank = next(
            (e.get("top_rank") for e in db.get_adventure_wishlist_for_user(target.id) if e["adventure"] == adventure),
            None,
        )
        if added_by_other:
            message = f"Added **{adventure}** to {target.display_name}'s wishlist."
            message += f" It's their #{rank} pick." if rank else " Their Top 3 is full, so it's under also interested."
        else:
            message = f"Added **{adventure}** to your wishlist."
            if rank:
                message += f" It's your #{rank} pick."
            else:
                message += " Your Top 3 is full, so it's under also interested; use `/wishlist top` to swap it in."
        if typed and typed != adventure:
            message += f"\n-# Matched from “{typed}”."
        if not added_by_other:
            message += f"\n{web_link_note(interaction.user, interaction.guild)}"
        await interaction.response.send_message(message, ephemeral=True, suppress_embeds=True)

    @wishlist_group.command(name="remove", description="Remove an adventure from the wishlist.")
    @app_commands.describe(
        adventure="The adventure name to remove",
        number="Adventure number from /wishlist browse",
        player="Another player to remove for (admin only)",
    )
    @app_commands.autocomplete(adventure=remove_adventure_autocomplete)
    async def wishlist_remove(
        self,
        interaction: discord.Interaction,
        adventure: str | None = None,
        number: int | None = None,
        player: discord.Member | None = None,
    ):
        if adventure and number is not None:
            await interaction.response.send_message(
                "Provide either `adventure` or `number`, not both.",
                ephemeral=True,
            )
            return

        if number is not None:
            catalog = _wishlist_browse_catalog()
            resolved = resolve_wishlist_number(catalog, number)
            if not resolved:
                await interaction.response.send_message(
                    f"Invalid number. Use `/wishlist browse` to see options 1–{len(catalog)}.",
                    ephemeral=True,
                )
                return
            adventure = resolved
        else:
            adventure = (adventure or "").strip()
            if not adventure:
                await interaction.response.send_message(
                    "Please provide an adventure name or a `number` from `/wishlist browse`.",
                    ephemeral=True,
                )
                return

        if player and player.id != interaction.user.id:
            if not interaction.user.guild_permissions.administrator:
                await interaction.response.send_message(
                    "Only admins can manage another player's wishlist entry.",
                    ephemeral=True,
                )
                return

        target = player or interaction.user
        added_by_other = target.id != interaction.user.id

        target_names = [entry["adventure"] for entry in db.get_adventure_wishlist_for_user(target.id)]
        adventure = find_matching_name(adventure, target_names, get_catalog()) or adventure
        if not db.remove_adventure_wishlist(target.id, adventure):
            message = f"{target.display_name} hasn't wishlisted **{adventure}**."
            if number is None and adventure.isdigit():
                message += f" To remove by list number, use `number:{adventure}`."
            await interaction.response.send_message(message, ephemeral=True)
            return

        if added_by_other:
            message = f"Removed **{adventure}** from {target.display_name}'s wishlist."
        else:
            message = f"Removed **{adventure}** from your wishlist.\n{web_link_note(interaction.user, interaction.guild)}"
        await interaction.response.send_message(message, ephemeral=True, suppress_embeds=True)

    @wishlist_group.command(name="top", description="Choose your Top 3: the requests that count most when picking what to run.")
    @app_commands.describe(
        adventure="One of your requests, or a new adventure to add",
        rank="Where to put it (default #1); the others move down",
        player="Another player to set it for (admin only)",
    )
    @app_commands.choices(rank=[
        app_commands.Choice(name="#1", value=1),
        app_commands.Choice(name="#2", value=2),
        app_commands.Choice(name="#3", value=3),
        app_commands.Choice(name="Take out of my Top 3", value=0),
    ])
    @app_commands.autocomplete(adventure=top_adventure_autocomplete)
    async def wishlist_top(
        self,
        interaction: discord.Interaction,
        adventure: str,
        rank: app_commands.Choice[int] | None = None,
        player: discord.Member | None = None,
    ):
        if player and player.id != interaction.user.id and not (
            interaction.guild and interaction.user.guild_permissions.administrator
        ):
            await interaction.response.send_message(
                "Only admins can manage another player's wishlist.", ephemeral=True
            )
            return

        if player and player.bot:
            await interaction.response.send_message("Bots can't be wishlisted.", ephemeral=True)
            return

        target = player or interaction.user
        for_self = target.id == interaction.user.id
        whose = "your" if for_self else f"{target.display_name}'s"
        new_rank = None if rank and rank.value == 0 else (rank.value if rank else 1)
        typed = adventure.strip()
        if not typed:
            await interaction.response.send_message("Please provide an adventure name.", ephemeral=True)
            return

        entries = db.get_adventure_wishlist_for_user(target.id)
        before = [e["adventure"] for e in sorted((e for e in entries if e.get("top_rank")), key=lambda e: e["top_rank"])]
        matched = find_matching_name(typed, [entry["adventure"] for entry in entries], get_catalog())
        prefix = ""
        if not matched:
            if new_rank is None:
                who = "You haven't" if for_self else f"{target.display_name} hasn't"
                await interaction.response.send_message(f"{who} wishlisted **{typed}**.", ephemeral=True)
                return
            # Not on their list yet: add it, then put it in the requested slot.
            matched = resolve_adventure_name(typed, _known_adventure_names(_wishlist_browse_catalog()), get_catalog())
            db.add_adventure_wishlist(target.id, matched, target.display_name, interaction.user.id)
            prefix = f"Added **{matched}** to {whose} wishlist.\n"

        after = db.set_adventure_wishlist_rank(target.id, matched, new_rank) or []
        message = prefix + format_top_change(matched, before, after, whose=whose)
        if prefix and typed != matched:
            message += f"\n-# Matched from “{typed}”."
        if for_self:
            message += f"\n{web_link_note(interaction.user, interaction.guild)}"
        await interaction.response.send_message(message, ephemeral=True, suppress_embeds=True)

    @wishlist_group.command(name="list", description="View adventure wishlist entries.")
    @app_commands.describe(
        all="Show every wishlist entry (admin only)",
        player="View another player's list (admin only)",
    )
    async def wishlist_list(
        self,
        interaction: discord.Interaction,
        all: bool = False,
        player: discord.Member | None = None,
    ):
        is_admin = bool(
            interaction.guild and interaction.user.guild_permissions.administrator
        )
        own_list = False

        if all:
            if not is_admin:
                await interaction.response.send_message(
                    "Only admins can view the full wishlist.",
                    ephemeral=True,
                )
                return

            entries = db.get_adventure_wishlist()
            body = format_player_wishlists(build_player_wishlists(entries))
            title = "Adventure Wishlist by Player"
        elif player and player.id != interaction.user.id:
            if not is_admin:
                await interaction.response.send_message(
                    "Only admins can view another player's wishlist.",
                    ephemeral=True,
                )
                return

            entries = db.get_adventure_wishlist_for_user(player.id)
            body = format_user_wishlist(entries)
            title = f"{player.display_name}'s Wishlist"
        else:
            entries = db.get_adventure_wishlist_for_user(interaction.user.id)
            body = format_user_wishlist(entries)
            title = "Your Adventure Wishlist"
            own_list = True

        if len(body) > 3500:  # leaves room for the link under Discord's 4096 limit
            body = body[:3497] + "..."
        if own_list:
            body += f"\n\n{web_link_note(interaction.user, interaction.guild)}"

        embed = discord.Embed(title=title, description=body, color=discord.Color.gold())
        await interaction.response.send_message(embed=embed, ephemeral=True)

    async def trim_adventure_autocomplete(self, interaction: discord.Interaction, current: str):
        catalog = build_wishlist_catalog(db.get_adventure_wishlist())
        current_lower = current.lower()
        choices = []
        for item in catalog:
            name = item["adventure"]
            if current_lower and current_lower not in name.lower():
                continue
            choices.append(app_commands.Choice(name=name[:100], value=name[:100]))
            if len(choices) >= 25:
                break
        return choices

    @staticmethod
    def _unique_members(members: list[discord.Member | None]) -> list[discord.Member]:
        unique: list[discord.Member] = []
        seen: set[int] = set()
        for member in members:
            if member is None or member.id in seen:
                continue
            seen.add(member.id)
            unique.append(member)
        return unique

    @wishlist_group.command(
        name="trim",
        description="After a session, remove an adventure, selected players, or everyone except keep.",
    )
    @app_commands.describe(
        adventure="Adventure to trim (defaults to the latest /gotime session)",
        number="Adventure number from /wishlist browse",
        player="Remove this player instead of everyone listed",
        player2="Another player to remove",
        player3="Another player to remove",
        player4="Another player to remove",
        player5="Another player to remove",
        keep="Leave this player on the list; remove everyone else",
        keep2="Another player to leave on the list",
        keep3="Another player to leave on the list",
        keep4="Another player to leave on the list",
        keep5="Another player to leave on the list",
    )
    @app_commands.autocomplete(adventure=trim_adventure_autocomplete)
    @app_commands.checks.has_permissions(administrator=True)
    async def wishlist_trim(
        self,
        interaction: discord.Interaction,
        adventure: str | None = None,
        number: int | None = None,
        player: discord.Member | None = None,
        player2: discord.Member | None = None,
        player3: discord.Member | None = None,
        player4: discord.Member | None = None,
        player5: discord.Member | None = None,
        keep: discord.Member | None = None,
        keep2: discord.Member | None = None,
        keep3: discord.Member | None = None,
        keep4: discord.Member | None = None,
        keep5: discord.Member | None = None,
    ):
        if adventure and number is not None:
            await interaction.response.send_message(
                "Provide either `adventure` or `number`, not both.",
                ephemeral=True,
            )
            return

        if adventure is not None:
            adventure = adventure.strip()
            if not adventure:
                await interaction.response.send_message("Please provide an adventure name.", ephemeral=True)
                return
            wishlist_names = _known_adventure_names(build_wishlist_catalog(db.get_adventure_wishlist()))
            adventure = find_matching_name(adventure, wishlist_names, get_catalog()) or adventure
        elif number is not None:
            catalog = _wishlist_browse_catalog()
            resolved = resolve_wishlist_number(catalog, number)
            if not resolved:
                await interaction.response.send_message(
                    f"Invalid number. Use `/wishlist browse` to see options 1–{len(catalog)}.",
                    ephemeral=True,
                )
                return
            adventure = resolved
        else:
            session_name = self._derive_adventure_name()
            if not session_name:
                await interaction.response.send_message(
                    "Could not determine the adventure. Pass `adventure` or `number`, or run `/gotime` first.",
                    ephemeral=True,
                )
                return
            matched = match_wishlist_adventure(
                build_wishlist_catalog(db.get_adventure_wishlist()),
                session_name,
            )
            if not matched:
                await interaction.response.send_message(
                    f"Could not match the latest session **{session_name}** to a wishlist adventure. "
                    "Pass `adventure` or `number`.",
                    ephemeral=True,
                )
                return
            adventure = matched

        remove_targets = self._unique_members([player, player2, player3, player4, player5])
        keep_targets = self._unique_members([keep, keep2, keep3, keep4, keep5])
        remove_humans = [member for member in remove_targets if not member.bot]
        keep_humans = [member for member in keep_targets if not member.bot]
        if (remove_targets and not remove_humans) or (keep_targets and not keep_humans):
            await interaction.response.send_message("Bots can't be wishlisted.", ephemeral=True)
            return
        if remove_humans and keep_humans:
            await interaction.response.send_message(
                "Use `player` to remove people, or `keep` to leave people, not both.",
                ephemeral=True,
            )
            return

        name_by_id = {member.id: member.display_name for member in [*remove_humans, *keep_humans]}
        entries = db.get_adventure_wishlist_for_adventure(adventure)
        delete_ids, not_listed_ids, abort = plan_wishlist_trim(
            entries,
            remove_ids=[member.id for member in remove_humans] if remove_humans else None,
            keep_ids=[member.id for member in keep_humans] if keep_humans else None,
        )
        removed = [] if abort else db.remove_adventure_wishlist_entries(adventure, delete_ids)
        remaining = (
            db.get_adventure_wishlist_for_adventure(adventure)
            if remove_humans or keep_humans
            else []
        )
        message = format_trim_result(
            adventure,
            removed,
            targeted=bool(remove_humans),
            kept=bool(keep_humans),
            abort=abort,
            remaining=remaining,
            not_listed_names=[name_by_id[user_id] for user_id in not_listed_ids],
        )
        await interaction.response.send_message(message, ephemeral=True)

    @app_commands.command(name="gotime", description="Log the current session with everyone in your voice channel.")
    @app_commands.checks.has_permissions(administrator=True)
    async def gotime(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        await self._run_gotime(interaction, preview=False)

    @app_commands.command(
        name="gotime-preview",
        description="Preview what /gotime would log without saving or clearing character selections.",
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def gotime_preview(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        await self._run_gotime(interaction, preview=True)

    @app_commands.command(name="rewards", description="Post session rewards to #dan-session-logs and link in #dan-text.")
    @app_commands.describe(
        rewards="Gold and magic items (e.g. `116.67gp each, ring of protection (guardian), scroll of tongues`)",
        adventure="Adventure name (defaults to the latest /gotime session)",
        streaming="Streaming time (defaults to `2 hours streaming`)",
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def rewards(
        self,
        interaction: discord.Interaction,
        rewards: str,
        adventure: str | None = None,
        streaming: str = DEFAULT_STREAMING,
    ):
        await interaction.response.defer(ephemeral=True)

        lookup_failed = False
        players: list[dict] = []
        try:
            rewards_session = db.get_rewards_session()
            if rewards_session:
                players = db.get_session_player_details(rewards_session["id"])
        except Exception as e:
            log(f"[Sessions] Could not look up the /rewards session: {e}")
            rewards_session, lookup_failed = None, True
        if lookup_failed:
            resolved_adventure = adventure or self._warhorn_current_session_name()
        else:
            resolved_adventure = adventure or self._derive_adventure_name(rewards_session)
        participant_ids = [player["discord_user_id"] for player in players]

        try:
            message_text = self._format_rewards_message(
                rewards,
                resolved_adventure,
                streaming,
                participant_ids=participant_ids,
            )
        except ValueError:
            await interaction.followup.send(
                "Could not determine the adventure name. Run `/gotime` first or pass the `adventure` option.",
                ephemeral=True,
            )
            return

        try:
            logs_channel = await self._get_channel(DAN_SESSION_LOGS_CHANNEL_ID)
            text_channel = await self._get_channel(DAN_TEXT_CHANNEL_ID)
        except Exception as e:
            await interaction.followup.send(f"Could not access a target channel: {e}", ephemeral=True)
            return

        logs_message = await logs_channel.send(message_text)

        adventure_label = resolved_adventure or message_text.split(",")[0]
        saved, recipients = None, [p for p in players if p["discord_user_id"] != interaction.user.id]
        try:
            saved = self._save_rewards(
                rewards, adventure_label, streaming, message_text, logs_message, rewards_session, recipients,
                dm_user_id=interaction.user.id,
            )
        except Exception as e:
            log(f"[Sessions] Could not save rewards for {adventure_label} ({logs_message.jump_url}): {e}")

        await text_channel.send(
            f"📋 **Rewards posted** for {adventure_label} → {logs_message.jump_url}"
        )

        reply = f"Posted rewards to {logs_channel.mention} and linked in {text_channel.mention}."
        if saved is None:
            await interaction.followup.send(
                f"{reply}\n⚠️ The rewards were **not saved to the database**. The post is the only record: "
                f"{logs_message.jump_url}",
                ephemeral=True,
            )
            return

        if saved["replaced"]:
            reply += "\nSaved. This replaces the rewards saved earlier for this session."
        else:
            reply += "\nSaved."
        if saved["others"]:
            names = ", ".join(f"**{other['adventure']}**" for other in saved["others"])
            reply += f"\nAlso saved for tonight: {names}. If this post corrects it, use the Replace button."
        if recipients:
            reply += "\nRecipients are the players `/gotime` logged. Change them below if someone was only listening."
        else:
            reply += "\nNo players were logged for this session, so pick who received rewards below."
        await interaction.followup.send(
            reply,
            ephemeral=True,
            view=RewardRecipientsView(
                saved["id"], [p["discord_user_id"] for p in recipients], interaction.user.id, saved["others"]
            ),
        )

    @staticmethod
    def _save_rewards(
        rewards: str,
        adventure: str,
        streaming: str,
        message_text: str,
        logs_message,
        session: dict | None,
        recipients: list[dict],
        *,
        dm_user_id: int,
    ) -> dict:
        full_message = REWARDS_STATIC in rewards  # the whole post was typed, adventure name included
        if full_message:
            adventure = rewards.split(",")[0].strip()
        # An adventure typed for something other than the logged session isn't tied to that session.
        linked = session if session and same_adventure(adventure, session["session_name"]) else None
        gold, items = parse_gold_and_items(rewards.partition(",")[2] if full_message else rewards)
        return db.save_session_rewards(
            {
                "session_id": linked["id"] if linked else None,
                "warhorn_session_id": linked.get("warhorn_session_id") if linked else None,
                "session_date": game_night(),
                "adventure": adventure[:255],
                "adventure_code": adventure_code(adventure),
                "dm_user_id": dm_user_id,
                "gold_gp": gold,
                "downtime_days": parse_downtime(message_text),
                "streaming_hours": parse_streaming(rewards if full_message else streaming),
                "rewards_text": rewards,
                "posted_text": message_text,
                "recipients_known": bool(recipients),
                "discord_channel_id": logs_message.channel.id,
                "discord_message_id": logs_message.id,
                "discord_url": logs_message.jump_url,
                "source": "rewards_command",
            },
            items,
            recipients,
        )

    @gotime.error
    async def gotime_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        if isinstance(error, app_commands.MissingPermissions):
            await interaction.response.send_message("Only the GM can run this command.", ephemeral=True)

    @gotime_preview.error
    async def gotime_preview_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        if isinstance(error, app_commands.MissingPermissions):
            await interaction.response.send_message("Only the GM can run this command.", ephemeral=True)

    @rewards.error
    async def rewards_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        if isinstance(error, app_commands.MissingPermissions):
            await interaction.response.send_message("Only the GM can run this command.", ephemeral=True)

    @wishlist_trim.error
    async def wishlist_trim_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        if isinstance(error, app_commands.MissingPermissions):
            await interaction.response.send_message("Only the GM can run this command.", ephemeral=True)


async def setup(bot):
    await bot.add_cog(Sessions(bot))
