from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import random
import re
import socket
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import discord
import requests
from discord import app_commands
from discord.ext import commands

from clan_t17_lookup import ClanT17Lookup
from config import MAIN_GUILD_ID
from data_paths import data_path
from state_io import atomic_json_dump


LOGGER = logging.getLogger("Raid")
STATE_PATH = Path(data_path("raid_posts.json"))
PANEL_STATE_PATH = Path(data_path("raid_panel.json"))
CLAN_LINKS_PATH = Path(data_path("raid_clan_links.json"))
CONTROL_STATE_PATH = Path(data_path("raid_control.json"))
RAID_CONTENT_DIR = Path(data_path("raid_content", ensure_dir=False))
RAID_CHANNEL_ID = 1528077898177839244
CLAN_MEMBER_ROLE_NAME = "Basic Trained"
RAID_INITIATOR_ROLE_NAMES = {
    "Comp Fixer",
    "Scrim Fixer",
    "Map Maker",
    "Squad Maker",
    "Training Fixer",
    "7DR-SNCO",
}
RAID_INITIATOR_ROLE_LABEL = ", ".join(sorted(RAID_INITIATOR_ROLE_NAMES))
RAID_COOLDOWN_BYPASS_ROLE_NAME = "Administration"
GLOBAL_RAID_COOLDOWN_SECONDS = 5 * 60
SCHEDULED_SEED_CHECK_SECONDS = 15
MAX_SEED_SCHEDULE_DAYS = 7
HOME_CLAN_NAME = "7DR"
HOME_SERVER_STATS_URL = os.getenv(
    "RAID_HOME_STATS_URL",
    "https://frostbite.bifrostgaming.com/hll/leaderboards/servers/27f605bce0f7",
).strip()
HOME_SERVER_ANNOUNCEMENT = "7DR server is seeding! Hop in for VIP!"
MAX_VISIBLE_RAIDERS = 28
LIVE_REFRESH_SECONDS = 60
LIVE_REFRESH_MAX_AGE_SECONDS = 8 * 60 * 60
RAID_PURGE_SECONDS = 12 * 60 * 60
RAID_MEDIA_EXTENSIONS = {".gif", ".png"}
RAID_EMBED_IMAGE_EXTENSIONS = {".gif", ".png"}
MAX_STATS_RESPONSE_BYTES = 2 * 1024 * 1024
BIFROST_SERVER_PATTERN = re.compile(r"/servers/([A-Za-z0-9-]+)", re.IGNORECASE)
FROSTBITE_TOKEN_URL = "https://frostbite.bifrostgaming.com/api/keycloak/token"
FROSTBITE_GRAPHQL_URL = "https://api.dev.bifrostgaming.com/graphql"
UK_TIMEZONE = ZoneInfo("Europe/London")


def _safe_text(value: str, *, markdown: bool = False) -> str:
    value = discord.utils.escape_mentions(value.strip())
    return discord.utils.escape_markdown(value) if markdown else value


def _valid_stats_url(value: str) -> bool:
    try:
        parsed = urlparse(value.strip())
        parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme in {"http", "https"}
        and bool(parsed.netloc)
        and bool(parsed.hostname)
        and parsed.username is None
        and parsed.password is None
    )


def _parse_uk_seed_time(value: str) -> tuple[datetime | None, str | None]:
    """Parse a member-entered UK time and return an aware UTC datetime."""
    raw = " ".join(value.strip().split())
    now_utc = datetime.now(timezone.utc)
    now_uk = now_utc.astimezone(UK_TIMEZONE)
    local_naive: datetime | None = None

    time_match = re.fullmatch(
        r"(?:(today|tomorrow)\s+)?([01]?\d|2[0-3])[:.]([0-5]\d)",
        raw,
        flags=re.IGNORECASE,
    )
    if time_match:
        day_word, hour, minute = time_match.groups()
        target_date = now_uk.date()
        if day_word and day_word.casefold() == "tomorrow":
            target_date += timedelta(days=1)
        local_naive = datetime.combine(
            target_date,
            datetime.min.time(),
        ).replace(hour=int(hour), minute=int(minute))
        if day_word is None:
            tentative = local_naive.replace(tzinfo=UK_TIMEZONE)
            if tentative.astimezone(timezone.utc) <= now_utc:
                local_naive += timedelta(days=1)
    else:
        for date_format in (
            "%d/%m/%Y %H:%M",
            "%d/%m/%y %H:%M",
            "%Y-%m-%d %H:%M",
        ):
            try:
                local_naive = datetime.strptime(raw, date_format)
                break
            except ValueError:
                continue

    if local_naive is None:
        return None, (
            "Use UK time in one of these formats: `19:30`, `today 19:30`, "
            "`tomorrow 19:30`, or `27/07/2026 19:30`."
        )

    local_time = local_naive.replace(tzinfo=UK_TIMEZONE)
    # A nonexistent clock time during the spring DST jump will not round-trip.
    round_trip = (
        local_time.astimezone(timezone.utc)
        .astimezone(UK_TIMEZONE)
        .replace(tzinfo=None)
    )
    if round_trip != local_naive:
        return None, "That UK clock time does not exist because of the daylight-saving change."

    scheduled_utc = local_time.astimezone(timezone.utc)
    if scheduled_utc <= now_utc:
        return None, "That time has already passed in the UK."
    if scheduled_utc > now_utc + timedelta(days=MAX_SEED_SCHEDULE_DAYS):
        return None, f"Scheduled seeds must be within the next {MAX_SEED_SCHEDULE_DAYS} days."
    return scheduled_utc, None


def _format_uk_time(value: datetime) -> str:
    return value.astimezone(UK_TIMEZONE).strftime("%A %d %B %Y at %H:%M %Z")


class RaidModal(discord.ui.Modal, title="Initiate Raid"):
    clan_name = discord.ui.TextInput(
        label="Clan name",
        placeholder="7DR",
        min_length=1,
        max_length=80,
    )
    announcement = discord.ui.TextInput(
        label="Raid message",
        placeholder="7DR is raiding! Join us!",
        style=discord.TextStyle.paragraph,
        min_length=1,
        max_length=500,
    )
    stats_link = discord.ui.TextInput(
        label="Stats link (optional)",
        placeholder="https://... or leave blank",
        required=False,
        max_length=400,
    )

    def __init__(self, cog: "Raid") -> None:
        super().__init__()
        self.cog = cog

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None or interaction.channel is None:
            await interaction.response.send_message(
                "Raid posts can only be created in a server channel.",
                ephemeral=True,
            )
            return
        if not self.cog.can_initiate_raid(interaction.user):
            await interaction.response.send_message(
                f"Only members with one of these roles ({RAID_INITIATOR_ROLE_LABEL}) can initiate a raid.",
                ephemeral=True,
            )
            return

        supplied_stats_url = self.stats_link.value.strip()
        if supplied_stats_url and not _valid_stats_url(supplied_stats_url):
            await interaction.response.send_message(
                "Please enter a complete CRCON or Bifrost `http://` or `https://` link.",
                ephemeral=True,
            )
            return
        stats_url = self.cog.resolve_clan_stats_url(
            self.clan_name.value,
            supplied_stats_url,
        ) or ""

        await interaction.response.defer(ephemeral=True)
        await self.cog.create_post(
            interaction,
            clan_name=self.clan_name.value,
            announcement=self.announcement.value,
            stats_url=stats_url,
        )

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        LOGGER.exception("Raid modal failed", exc_info=error)
        message = "Something went wrong while creating the raid post."
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)


class InitiateRaidButton(discord.ui.Button):
    def __init__(self) -> None:
        super().__init__(
            label="Initiate Raid",
            style=discord.ButtonStyle.danger,
            emoji="⚔️",
            custom_id="raid:initiate",
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        cog = interaction.client.get_cog("Raid")
        if not isinstance(cog, Raid):
            await interaction.response.send_message("The raid tool is unavailable.", ephemeral=True)
            return
        if not cog.can_initiate_raid(interaction.user):
            await interaction.response.send_message(
                f"Only members with one of these roles ({RAID_INITIATOR_ROLE_LABEL}) can initiate a raid.",
                ephemeral=True,
            )
            return
        await interaction.response.send_modal(RaidModal(cog))


class Seed7DRButton(discord.ui.Button):
    def __init__(self) -> None:
        super().__init__(
            label="Seed 7DR",
            style=discord.ButtonStyle.primary,
            emoji="🌱",
            custom_id="raid:seed_7dr",
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        cog = interaction.client.get_cog("Raid")
        if not isinstance(cog, Raid):
            await interaction.response.send_message("The raid tool is unavailable.", ephemeral=True)
            return
        if not cog.can_initiate_raid(interaction.user):
            await interaction.response.send_message(
                f"Only members with one of these roles ({RAID_INITIATOR_ROLE_LABEL}) can initiate a raid.",
                ephemeral=True,
            )
            return
        await interaction.response.send_message(
            "Would you like to seed immediately or schedule an interest post?",
            view=SeedTimingView(),
            ephemeral=True,
        )


class ScheduleSeedModal(discord.ui.Modal, title="Schedule 7DR Seeding"):
    desired_time = discord.ui.TextInput(
        label="Start time (UK time)",
        placeholder="19:30 or tomorrow 19:30",
        min_length=4,
        max_length=40,
    )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        cog = interaction.client.get_cog("Raid")
        if not isinstance(cog, Raid):
            await interaction.response.send_message("The raid tool is unavailable.", ephemeral=True)
            return
        if not cog.can_initiate_raid(interaction.user):
            await interaction.response.send_message(
                f"Only members with one of these roles ({RAID_INITIATOR_ROLE_LABEL}) can schedule seeding.",
                ephemeral=True,
            )
            return

        scheduled_for, error = _parse_uk_seed_time(self.desired_time.value)
        if scheduled_for is None:
            await interaction.response.send_message(error or "Invalid start time.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        await cog.create_scheduled_seed(interaction, scheduled_for=scheduled_for)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        LOGGER.exception("Scheduled seed modal failed", exc_info=error)
        message = "Something went wrong while scheduling the seed."
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)


class SeedTimingView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=180)

    @discord.ui.button(label="Seed Now", emoji="🚀", style=discord.ButtonStyle.success)
    async def seed_now(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        cog = interaction.client.get_cog("Raid")
        if not isinstance(cog, Raid):
            await interaction.response.send_message("The raid tool is unavailable.", ephemeral=True)
            return
        if not cog.can_initiate_raid(interaction.user):
            await interaction.response.send_message(
                f"Only members with one of these roles ({RAID_INITIATOR_ROLE_LABEL}) can initiate seeding.",
                ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        await cog.create_post(
            interaction,
            clan_name=HOME_CLAN_NAME,
            announcement=HOME_SERVER_ANNOUNCEMENT,
            stats_url=HOME_SERVER_STATS_URL,
        )

    @discord.ui.button(label="Schedule Seed", emoji="🕒", style=discord.ButtonStyle.primary)
    async def schedule_seed(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        cog = interaction.client.get_cog("Raid")
        if not isinstance(cog, Raid):
            await interaction.response.send_message("The raid tool is unavailable.", ephemeral=True)
            return
        if not cog.can_initiate_raid(interaction.user):
            await interaction.response.send_message(
                f"Only members with one of these roles ({RAID_INITIATOR_ROLE_LABEL}) can schedule seeding.",
                ephemeral=True,
            )
            return
        await interaction.response.send_modal(ScheduleSeedModal())


class RaidLauncherView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)
        self.add_item(InitiateRaidButton())
        self.add_item(Seed7DRButton())


class RaidSignupView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Join Raid",
        style=discord.ButtonStyle.success,
        emoji="✅",
        custom_id="raid:join",
    )
    async def join(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        cog = interaction.client.get_cog("Raid")
        if not isinstance(cog, Raid):
            await interaction.response.send_message("The raid tool is unavailable.", ephemeral=True)
            return
        await cog.update_signup(interaction, joining=True)

    @discord.ui.button(
        label="Leave",
        style=discord.ButtonStyle.secondary,
        emoji="↩️",
        custom_id="raid:leave",
    )
    async def leave(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        cog = interaction.client.get_cog("Raid")
        if not isinstance(cog, Raid):
            await interaction.response.send_message("The raid tool is unavailable.", ephemeral=True)
            return
        await cog.update_signup(interaction, joining=False)

    @discord.ui.button(
        label="Initiate Raid",
        style=discord.ButtonStyle.danger,
        emoji="⚔️",
        custom_id="raid:initiate_from_post",
    )
    async def initiate(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        cog = interaction.client.get_cog("Raid")
        if not isinstance(cog, Raid):
            await interaction.response.send_message("The raid tool is unavailable.", ephemeral=True)
            return
        if not cog.can_initiate_raid(interaction.user):
            await interaction.response.send_message(
                f"Only members with one of these roles ({RAID_INITIATOR_ROLE_LABEL}) can initiate a raid.",
                ephemeral=True,
            )
            return
        await interaction.response.send_modal(RaidModal(cog))

    @discord.ui.button(
        label="Seed 7DR",
        style=discord.ButtonStyle.primary,
        emoji="🌱",
        custom_id="raid:seed_7dr_from_post",
    )
    async def seed_7dr(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        cog = interaction.client.get_cog("Raid")
        if not isinstance(cog, Raid):
            await interaction.response.send_message("The raid tool is unavailable.", ephemeral=True)
            return
        if not cog.can_initiate_raid(interaction.user):
            await interaction.response.send_message(
                f"Only members with one of these roles ({RAID_INITIATOR_ROLE_LABEL}) can initiate a raid.",
                ephemeral=True,
            )
            return
        await interaction.response.send_message(
            "Would you like to seed immediately or schedule an interest post?",
            view=SeedTimingView(),
            ephemeral=True,
        )


class ScheduledSeedSignupView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)

    @discord.ui.button(
        label="I'm Interested",
        style=discord.ButtonStyle.success,
        emoji="✅",
        custom_id="raid:scheduled_seed_join",
    )
    async def join(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        cog = interaction.client.get_cog("Raid")
        if not isinstance(cog, Raid):
            await interaction.response.send_message("The raid tool is unavailable.", ephemeral=True)
            return
        await cog.update_signup(interaction, joining=True)

    @discord.ui.button(
        label="AFK Possible",
        style=discord.ButtonStyle.primary,
        emoji="💤",
        custom_id="raid:scheduled_seed_afk_possible",
    )
    async def afk_possible(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        cog = interaction.client.get_cog("Raid")
        if not isinstance(cog, Raid):
            await interaction.response.send_message("The raid tool is unavailable.", ephemeral=True)
            return
        await cog.update_signup(interaction, joining=True, afk_possible=True)

    @discord.ui.button(
        label="Withdraw",
        style=discord.ButtonStyle.secondary,
        emoji="↩️",
        custom_id="raid:scheduled_seed_leave",
    )
    async def leave(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        cog = interaction.client.get_cog("Raid")
        if not isinstance(cog, Raid):
            await interaction.response.send_message("The raid tool is unavailable.", ephemeral=True)
            return
        await cog.update_signup(interaction, joining=False)


class Raid(commands.Cog):
    raideveryone_group = app_commands.Group(
        name="raideveryone",
        description="Control @everyone pings for new raid calls.",
        guild_ids=[MAIN_GUILD_ID],
    )

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        RAID_CONTENT_DIR.mkdir(parents=True, exist_ok=True)
        self._lock = asyncio.Lock()
        self._creation_lock = asyncio.Lock()
        self._bifrost_lock = asyncio.Lock()
        self._frostbite_token: str | None = None
        self._frostbite_token_expires_at = 0.0
        self._bifrost_server_ids: dict[str, str] = {}
        self._t17_lookup = ClanT17Lookup(logger=LOGGER)
        self._clan_links = self._load_clan_links()
        self._control_state = self._load_control_state()
        self._posts = self._load_posts()
        bot.add_view(RaidLauncherView())
        bot.add_view(RaidSignupView())
        bot.add_view(ScheduledSeedSignupView())
        self._panel_task = bot.loop.create_task(self._ensure_panel())
        self._live_refresh_task = bot.loop.create_task(self._live_refresh_loop())
        self._scheduled_seed_task = bot.loop.create_task(self._scheduled_seed_loop())

    def cog_unload(self) -> None:
        self._panel_task.cancel()
        self._live_refresh_task.cancel()
        self._scheduled_seed_task.cancel()

    def _load_posts(self) -> dict[str, dict[str, object]]:
        if not STATE_PATH.exists():
            return {}
        try:
            with STATE_PATH.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
            if not isinstance(data, dict):
                return {}
            # A restart may have interrupted activation after the status lock was set.
            for post in data.values():
                if isinstance(post, dict) and post.get("status") == "activating_seed":
                    post["status"] = "scheduled_seed"
            return data
        except (OSError, json.JSONDecodeError):
            LOGGER.exception("Could not load %s; starting with empty raid state", STATE_PATH)
            return {}

    def _save_posts(self) -> None:
        atomic_json_dump(STATE_PATH, self._posts, ensure_ascii=False)

    def _load_control_state(self) -> dict[str, object]:
        if not CONTROL_STATE_PATH.exists():
            return {}
        try:
            with CONTROL_STATE_PATH.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            LOGGER.exception("Could not load raid control state")
            return {}

    def _save_control_state(self) -> None:
        atomic_json_dump(CONTROL_STATE_PATH, self._control_state, ensure_ascii=False)

    @staticmethod
    def can_initiate_raid(user: discord.abc.User) -> bool:
        return isinstance(user, discord.Member) and any(
            role.name in RAID_INITIATOR_ROLE_NAMES for role in user.roles
        )

    @staticmethod
    def can_bypass_raid_cooldown(user: discord.abc.User) -> bool:
        return isinstance(user, discord.Member) and any(
            role.name == RAID_COOLDOWN_BYPASS_ROLE_NAME for role in user.roles
        )

    def everyone_ping_enabled(self) -> bool:
        value = self._control_state.get("everyone_ping_enabled", True)
        return value if isinstance(value, bool) else True

    @staticmethod
    def _choose_raid_media(
        max_upload_bytes: int,
        *,
        allowed_extensions: set[str] = RAID_MEDIA_EXTENSIONS,
    ) -> Path | None:
        try:
            candidates = [
                path
                for path in RAID_CONTENT_DIR.iterdir()
                if path.is_file()
                and path.suffix.casefold() in allowed_extensions
                and 0 < path.stat().st_size <= max_upload_bytes
            ]
        except OSError:
            LOGGER.exception("Could not inspect raid content directory %s", RAID_CONTENT_DIR)
            return None
        return random.choice(candidates) if candidates else None

    @staticmethod
    def _raid_media_file(post: dict[str, object]) -> discord.File | None:
        stored_name = Path(str(post.get("media_filename") or "")).name
        attachment_name = str(post.get("media_attachment_name") or "").strip()
        if not stored_name or not attachment_name:
            return None
        media_path = RAID_CONTENT_DIR / stored_name
        if media_path.suffix.casefold() not in RAID_MEDIA_EXTENSIONS or not media_path.is_file():
            return None
        try:
            return discord.File(media_path, filename=attachment_name)
        except OSError:
            LOGGER.exception("Could not open raid media file %s", media_path)
            return None

    async def _set_everyone_ping(
        self,
        interaction: discord.Interaction,
        *,
        enabled: bool,
    ) -> None:
        if not self.can_initiate_raid(interaction.user):
            await interaction.response.send_message(
                f"Only members with one of these roles ({RAID_INITIATOR_ROLE_LABEL}) can change raid pings.",
                ephemeral=True,
            )
            return
        self._control_state["everyone_ping_enabled"] = enabled
        self._save_control_state()
        status = "on" if enabled else "off"
        await interaction.response.send_message(
            f"Raid @everyone pings are now {status}.",
            ephemeral=True,
        )

    @raideveryone_group.command(name="on", description="Enable @everyone pings for new raids.")
    async def raideveryone_on(self, interaction: discord.Interaction) -> None:
        await self._set_everyone_ping(interaction, enabled=True)

    @raideveryone_group.command(name="off", description="Disable @everyone pings for new raids.")
    async def raideveryone_off(self, interaction: discord.Interaction) -> None:
        await self._set_everyone_ping(interaction, enabled=False)

    @staticmethod
    def _server_key(stats_url: str) -> str:
        parsed = urlparse(stats_url)
        hostname = (parsed.hostname or "").casefold()
        bifrost_match = BIFROST_SERVER_PATTERN.search(parsed.path)
        if hostname.endswith(".bifrostgaming.com") and bifrost_match:
            return f"bifrost:{bifrost_match.group(1).casefold()}"
        path = parsed.path or ""
        api_index = path.casefold().find("/api/")
        prefix = path[:api_index] if api_index >= 0 else ""
        port = f":{parsed.port}" if parsed.port else ""
        return f"crcon:{hostname}{port}{prefix.rstrip('/').casefold()}"

    @staticmethod
    def _clan_key(clan_name: str) -> str:
        return " ".join(clan_name.casefold().split())

    def _load_clan_links(self) -> dict[str, dict[str, str]]:
        if not CLAN_LINKS_PATH.exists():
            return {}
        try:
            with CLAN_LINKS_PATH.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            LOGGER.exception("Could not load saved raid clan links")
            return {}

    def _save_clan_links(self) -> None:
        atomic_json_dump(
            CLAN_LINKS_PATH,
            self._clan_links,
            ensure_ascii=False,
            sort_keys=True,
        )

    def resolve_clan_stats_url(self, clan_name: str, supplied_url: str) -> str | None:
        key = self._clan_key(clan_name)
        if supplied_url:
            self._clan_links[key] = {
                "clan_name": clan_name.strip(),
                "stats_url": supplied_url,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
            self._save_clan_links()
            return supplied_url
        entry = self._clan_links.get(key)
        if not isinstance(entry, dict):
            return None
        saved_url = str(entry.get("stats_url") or "").strip()
        return saved_url if _valid_stats_url(saved_url) else None

    def _load_panel_message_id(self) -> int | None:
        if not PANEL_STATE_PATH.exists():
            return None
        try:
            with PANEL_STATE_PATH.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
            return int(data["message_id"])
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
            LOGGER.warning("Could not load the saved raid panel message ID")
            return None

    def _save_panel_message_id(self, message_id: int) -> None:
        atomic_json_dump(
            PANEL_STATE_PATH,
            {"channel_id": RAID_CHANNEL_ID, "message_id": message_id},
        )

    async def _ensure_panel(self) -> None:
        await self.bot.wait_until_ready()
        channel = self.bot.get_channel(RAID_CHANNEL_ID)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(RAID_CHANNEL_ID)
            except (discord.Forbidden, discord.HTTPException):
                LOGGER.exception("Could not access raid channel %s", RAID_CHANNEL_ID)
                return

        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            LOGGER.error("Raid channel %s is not a text channel or thread", RAID_CHANNEL_ID)
            return

        message_id = self._load_panel_message_id()
        if message_id is not None:
            try:
                message = await channel.fetch_message(message_id)
                await message.edit(embed=self.build_launcher_embed(), view=RaidLauncherView())
                return
            except discord.NotFound:
                pass
            except (discord.Forbidden, discord.HTTPException):
                LOGGER.exception("Could not refresh raid panel message %s", message_id)
                return

        try:
            message = await channel.send(embed=self.build_launcher_embed(), view=RaidLauncherView())
            self._save_panel_message_id(message.id)
        except (OSError, discord.Forbidden, discord.HTTPException):
            LOGGER.exception("Could not create the raid panel in channel %s", RAID_CHANNEL_ID)

    @staticmethod
    def _first_nested_value(payload: object, keys: tuple[str, ...]) -> object | None:
        if isinstance(payload, dict):
            for key in keys:
                value = payload.get(key)
                if value not in (None, "", [], {}):
                    return value
            for value in payload.values():
                found = Raid._first_nested_value(value, keys)
                if found not in (None, "", [], {}):
                    return found
        return None

    @staticmethod
    def _first_nested_list(payload: object, keys: tuple[str, ...]) -> list[object] | None:
        """Find a named list while preserving an empty list as valid data."""
        if isinstance(payload, dict):
            for key in keys:
                value = payload.get(key)
                if isinstance(value, list):
                    return value
            for value in payload.values():
                found = Raid._first_nested_list(value, keys)
                if found is not None:
                    return found
        return None

    @staticmethod
    def _map_name(value: object) -> str | None:
        if isinstance(value, str):
            return value.strip() or None
        if isinstance(value, dict):
            for key in ("pretty_name", "name", "shortname", "id"):
                text = str(value.get(key) or "").strip()
                if text:
                    return text
            nested = value.get("map")
            if nested is not value:
                return Raid._map_name(nested)
        return None

    @staticmethod
    def _integer(value: object) -> int | None:
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _duration_seconds(value: object) -> int | None:
        seconds = Raid._integer(value)
        if seconds is not None:
            return max(0, seconds)
        if not isinstance(value, str):
            return None
        parts = value.strip().split(":")
        if len(parts) not in (2, 3):
            return None
        try:
            numbers = [int(part) for part in parts]
        except ValueError:
            return None
        if len(numbers) == 2:
            minutes, seconds = numbers
            return max(0, minutes * 60 + seconds)
        hours, minutes, seconds = numbers
        return max(0, hours * 3600 + minutes * 60 + seconds)

    @staticmethod
    def _format_duration(seconds: int) -> str:
        hours, remainder = divmod(max(0, seconds), 3600)
        minutes, seconds = divmod(remainder, 60)
        return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"

    @staticmethod
    def _player_records_from_list(
        value: object,
        *,
        allied_faction: object | None = None,
        axis_faction: object | None = None,
    ) -> list[dict[str, str]]:
        if not isinstance(value, list):
            return []
        player_records: list[dict[str, str]] = []
        seen: set[str] = set()
        for player in value:
            if not isinstance(player, dict):
                continue
            raw_id = None
            for key in ("player.id", "player_id", "playerId", "steam_id_64", "steam_id"):
                if player.get(key):
                    raw_id = player[key]
                    break
            player_id = str(raw_id or "").strip()
            normalized = player_id.casefold()
            if player_id and normalized not in seen:
                seen.add(normalized)
                raw_side = None
                for key in (
                    "team",
                    "side",
                    "faction",
                    "player.team",
                    "player_team",
                    "game.hll.player.team.index",
                ):
                    if player.get(key) not in (None, ""):
                        raw_side = player[key]
                        break

                side = ""
                if isinstance(raw_side, dict):
                    raw_side = (
                        raw_side.get("side")
                        or raw_side.get("team")
                        or raw_side.get("name")
                    )
                side_text = str(raw_side or "").strip()
                side_key = side_text.casefold()
                if allied_faction is not None and side_text == str(allied_faction):
                    side = "Allies"
                elif axis_faction is not None and side_text == str(axis_faction):
                    side = "Axis"
                elif "allies" in side_key or "allied" in side_key:
                    side = "Allies"
                elif "axis" in side_key:
                    side = "Axis"
                elif allied_faction is None and axis_faction is None:
                    # HLL RCON v2 uses 1 for Axis and 2 for Allies.
                    if side_text == "1":
                        side = "Axis"
                    elif side_text == "2":
                        side = "Allies"

                player_records.append({"player_id": player_id, "side": side})
        return player_records

    def _mapped_clan_members(
        self,
        guild_id: int | None,
        player_records: list[dict[str, str]],
    ) -> dict[int, str]:
        if guild_id is None or not player_records:
            return {}
        guild = self.bot.get_guild(guild_id)
        if guild is None:
            return {}
        role = discord.utils.get(guild.roles, name=CLAN_MEMBER_ROLE_NAME)
        if role is None:
            return {}

        online_players = {
            record["player_id"].casefold(): record.get("side", "")
            for record in player_records
            if record.get("player_id")
        }
        mapped_entries = self._t17_lookup.resolved_members_for_role(guild.id, CLAN_MEMBER_ROLE_NAME)
        t17_by_member: dict[int, str] = {}
        for entry in mapped_entries:
            try:
                member_id = int(entry.get("user_id"))
            except (TypeError, ValueError):
                continue
            t17_id = str(entry.get("t17_id") or "").strip()
            if t17_id:
                t17_by_member[member_id] = t17_id.casefold()

        return {
            member.id: online_players[t17_by_member[member.id]]
            for member in role.members
            if t17_by_member.get(member.id) in online_players
        }

    @staticmethod
    async def _url_resolves_publicly(url: str) -> bool:
        hostname = urlparse(url).hostname
        if not hostname:
            return False

        def resolve() -> list[tuple[object, ...]]:
            return socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)

        try:
            addresses = await asyncio.to_thread(resolve)
        except socket.gaierror:
            return False

        for address in addresses:
            try:
                ip = ipaddress.ip_address(address[4][0])
            except (ValueError, IndexError):
                return False
            if not ip.is_global:
                return False
        return bool(addresses)

    async def _fetch_public_json(self, url: str) -> dict[str, object] | None:
        if not await self._url_resolves_publicly(url):
            LOGGER.warning("Refusing non-public or unresolvable raid stats URL: %s", url)
            return None

        def request() -> dict[str, object] | None:
            response = requests.get(
                url,
                headers={"Accept": "application/json", "User-Agent": "7DR-RaidBot/1.0"},
                timeout=12,
                allow_redirects=False,
            )
            if response.status_code != 200:
                return None
            content_length = self._integer(response.headers.get("Content-Length"))
            if content_length is not None and content_length > MAX_STATS_RESPONSE_BYTES:
                return None
            if len(response.content) > MAX_STATS_RESPONSE_BYTES:
                return None
            payload = response.json()
            return payload if isinstance(payload, dict) else None

        try:
            return await asyncio.to_thread(request)
        except (requests.RequestException, json.JSONDecodeError, ValueError):
            LOGGER.info("Could not read public raid stats from %s", url, exc_info=True)
            return None

    def _parse_crcon_live_state(
        self,
        game_payload: dict[str, object],
        scoreboard_payload: dict[str, object] | None,
        public_info_payload: dict[str, object] | None = None,
    ) -> dict[str, object] | None:
        game_data: object = game_payload.get("result", game_payload)
        scoreboard_data: object = (
            scoreboard_payload.get("result", scoreboard_payload) if scoreboard_payload else None
        )
        public_info_data: object = (
            public_info_payload.get("result", public_info_payload)
            if public_info_payload
            else None
        )

        map_value = self._first_nested_value(
            public_info_data if public_info_data is not None else game_data,
            ("current_map", "currentMap", "map_name", "mapName", "map"),
        )
        map_name = self._map_name(map_value)
        if map_name is None and public_info_data is not None:
            map_name = self._map_name(
                self._first_nested_value(
                    game_data,
                    ("current_map", "currentMap", "map_name", "mapName", "map"),
                )
            )

        players = self._integer(
            self._first_nested_value(
                public_info_data if public_info_data is not None else game_data,
                (
                    "player_count",
                    "playerCount",
                    "num_players",
                    "current_players",
                ),
            )
        )
        if players is None:
            players = self._integer(
                self._first_nested_value(
                    game_data,
                    ("player_count", "playerCount", "num_players", "current_players"),
                )
            )
        allied = self._integer(
            self._first_nested_value(
                public_info_data if public_info_data is not None else game_data,
                ("num_allied_players", "allied_players", "allied"),
            )
        )
        axis = self._integer(
            self._first_nested_value(
                public_info_data if public_info_data is not None else game_data,
                ("num_axis_players", "axis_players", "axis"),
            )
        )
        if players is None and allied is not None and axis is not None:
            players = allied + axis

        player_list = None
        if scoreboard_data is not None:
            player_list = self._first_nested_list(
                scoreboard_data,
                ("players", "player_stats", "stats"),
            )
        if not isinstance(player_list, list):
            # Current CRCON versions expose the same ``stats`` player array on
            # get_live_game_stats as well as get_live_scoreboard.  Using it as
            # a fallback also keeps detection working when the scoreboard
            # endpoint is disabled or temporarily unavailable.
            game_player_list = self._first_nested_list(
                game_data,
                ("players", "player_stats", "stats"),
            )
            if isinstance(game_player_list, list):
                player_list = game_player_list

        if players is None and scoreboard_data is not None:
            players = self._integer(
                self._first_nested_value(
                    scoreboard_data,
                    ("player_count", "playerCount", "num_players", "current_players"),
                )
            )
            if players is None:
                if isinstance(player_list, list):
                    players = len(player_list)
        if players is None and isinstance(player_list, list):
            players = len(player_list)
        player_records = self._player_records_from_list(player_list)
        time_remaining_seconds = self._duration_seconds(
            self._first_nested_value(
                public_info_data if public_info_data is not None else game_data,
                (
                    "remaining_seconds",
                    "remainingSeconds",
                    "time_remaining",
                    "timeRemaining",
                    "remaining_time",
                    "map_time_remaining",
                ),
            )
        )

        max_players = self._integer(
            self._first_nested_value(
                public_info_data if public_info_data is not None else game_data,
                (
                    "max_players",
                    "maxPlayers",
                    "max_player_count",
                    "player_slots",
                    "slots",
                ),
            )
        )
        if map_name is None and players is None:
            return None
        return {
            "available": True,
            "source": "CRCON",
            "map": map_name or "Unknown",
            "players": players,
            "max_players": max_players,
            "time_remaining_seconds": time_remaining_seconds,
            "player_records": player_records,
            "player_detection_available": isinstance(player_list, list),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }

    async def _fetch_crcon_live_state(self, stats_url: str) -> dict[str, object] | None:
        parsed = urlparse(stats_url)
        path = parsed.path or ""
        api_index = path.lower().find("/api/")
        prefix = path[:api_index] if api_index >= 0 else ""
        origin = f"{parsed.scheme}://{parsed.netloc}{prefix.rstrip('/')}"
        game_url = f"{origin}/api/get_live_game_stats"
        scoreboard_url = f"{origin}/api/get_live_scoreboard"
        public_info_url = f"{origin}/api/get_public_info"

        game_payload, scoreboard_payload, public_info_payload = await asyncio.gather(
            self._fetch_public_json(game_url),
            self._fetch_public_json(scoreboard_url),
            self._fetch_public_json(public_info_url),
        )
        if game_payload is None and scoreboard_payload is None and public_info_payload is None:
            return None
        return self._parse_crcon_live_state(
            game_payload or {},
            scoreboard_payload,
            public_info_payload,
        )

    async def _get_frostbite_service_token(self) -> str:
        now = time.time()
        if self._frostbite_token and now < self._frostbite_token_expires_at - 30:
            return self._frostbite_token

        def request_token() -> tuple[str, int]:
            response = requests.post(
                FROSTBITE_TOKEN_URL,
                headers={"Accept": "application/json", "User-Agent": "7DR-RaidBot/1.0"},
                timeout=12,
            )
            response.raise_for_status()
            payload = response.json()
            token = str(payload.get("access_token") or "").strip()
            if not token:
                raise ValueError("Frostbite did not return a service token")
            return token, int(payload.get("expires_in") or 300)

        token, expires_in = await asyncio.to_thread(request_token)
        self._frostbite_token = token
        self._frostbite_token_expires_at = time.time() + max(60, expires_in)
        return token

    async def _frostbite_graphql(
        self,
        query: str,
        variables: dict[str, object],
        *,
        retry_auth: bool = True,
    ) -> dict[str, object]:
        token = await self._get_frostbite_service_token()

        def request() -> tuple[int, dict[str, object]]:
            response = requests.post(
                FROSTBITE_GRAPHQL_URL,
                headers={
                    "Accept": "application/json",
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                    "User-Agent": "7DR-RaidBot/1.0",
                },
                json={"query": query, "variables": variables},
                timeout=15,
            )
            payload = response.json()
            return response.status_code, payload if isinstance(payload, dict) else {}

        status, payload = await asyncio.to_thread(request)
        errors = payload.get("errors")
        error_messages = [
            str(error.get("message") or "Bifrost GraphQL error")
            for error in errors
            if isinstance(error, dict)
        ] if isinstance(errors, list) else []
        unauthenticated = status == 401 or any("authenticated" in message.lower() for message in error_messages)
        if unauthenticated and retry_auth:
            self._frostbite_token = None
            self._frostbite_token_expires_at = 0.0
            return await self._frostbite_graphql(query, variables, retry_auth=False)
        if status >= 400 or error_messages:
            raise RuntimeError("; ".join(error_messages) or f"Bifrost HTTP {status}")
        data = payload.get("data")
        if not isinstance(data, dict):
            raise RuntimeError("Bifrost returned no GraphQL data")
        return data

    async def _fetch_bifrost_live_state(self, stats_url: str) -> dict[str, object] | None:
        match = BIFROST_SERVER_PATTERN.search(urlparse(stats_url).path)
        if match is None:
            return None
        public_server_id = match.group(1)

        try:
            async with self._bifrost_lock:
                api_server_id = self._bifrost_server_ids.get(public_server_id)
                if api_server_id is None:
                    if re.fullmatch(
                        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
                        public_server_id,
                        re.IGNORECASE,
                    ):
                        api_server_id = public_server_id
                    else:
                        resolve_data = await self._frostbite_graphql(
                            """
                            query ServerIdFromShortId($gameType: String!, $shortId: String!) {
                              serverIdFromShortId(gameType: $gameType, shortId: $shortId)
                            }
                            """,
                            {"gameType": "HLL", "shortId": public_server_id},
                        )
                        api_server_id = str(resolve_data.get("serverIdFromShortId") or "").strip()
                    if not api_server_id:
                        raise RuntimeError("Bifrost could not resolve the public server ID")
                    self._bifrost_server_ids[public_server_id] = api_server_id

                data = await self._frostbite_graphql(
                    """
                    query RaidLive($serverId: ID!, $publicServerId: String!, $gameType: String!) {
                      getGameState(serverId: $serverId, gameType: $gameType) { data timestamp }
                      getPlayers(serverId: $serverId, gameType: $gameType) { players totalCount timestamp }
                      serverMatches(gameType: $gameType, serverId: $publicServerId, limit: 0) {
                        activeMatch { mapName gamemode }
                      }
                    }
                    """,
                    {
                        "serverId": api_server_id,
                        "publicServerId": public_server_id,
                        "gameType": "HLL",
                    },
                )
        except (requests.RequestException, json.JSONDecodeError, ValueError, RuntimeError) as exc:
            LOGGER.warning(
                "Bifrost live state is unavailable for public server %s: %s",
                public_server_id,
                exc,
            )
            return None

        game_state_result = data.get("getGameState")
        game_state = game_state_result.get("data") if isinstance(game_state_result, dict) else {}
        payload = game_state if isinstance(game_state, dict) else {}
        players_result = data.get("getPlayers")
        player_count = self._integer(
            players_result.get("totalCount") if isinstance(players_result, dict) else None
        )
        if player_count is None:
            player_count = self._integer(payload.get("server.players.total"))
        player_list = players_result.get("players") if isinstance(players_result, dict) else None
        player_records = self._player_records_from_list(
            player_list,
            allied_faction=payload.get("game.hll.alliedfaction.index"),
            axis_faction=payload.get("game.hll.axisfaction.index"),
        )

        matches_result = data.get("serverMatches")
        active_match = matches_result.get("activeMatch") if isinstance(matches_result, dict) else {}
        map_name = self._map_name(
            active_match.get("mapName") if isinstance(active_match, dict) else None
        ) or self._map_name(payload.get("server.map.name") or payload.get("mapId"))
        updated_at = (
            str(game_state_result.get("timestamp") or datetime.now(timezone.utc).isoformat())
            if isinstance(game_state_result, dict)
            else datetime.now(timezone.utc).isoformat()
        )

        return {
            "available": True,
            "source": "Bifrost",
            "map": map_name or "Unknown",
            "players": player_count,
            "max_players": self._integer(payload.get("server.players.max")),
            "time_remaining_seconds": self._duration_seconds(
                payload.get("server.map.timeremaining")
            ),
            "player_records": player_records,
            "player_detection_available": isinstance(player_list, list),
            "updated_at": updated_at,
        }

    async def _fetch_live_state(self, stats_url: str, guild_id: int | None = None) -> dict[str, object]:
        hostname = (urlparse(stats_url).hostname or "").lower()
        if hostname == "frostbite.bifrostgaming.com" or hostname.endswith(".bifrostgaming.com"):
            state = await self._fetch_bifrost_live_state(stats_url)
        else:
            state = await self._fetch_crcon_live_state(stats_url)
        if state is None:
            return {
                "available": False,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
        player_records = [
            record
            for record in state.pop("player_records", [])
            if isinstance(record, dict)
        ]
        clan_member_sides = self._mapped_clan_members(guild_id, player_records)
        state["clan_member_ids"] = list(clan_member_sides)
        state["clan_member_sides"] = {
            str(member_id): side for member_id, side in clan_member_sides.items()
        }
        return state

    async def _refresh_post_message(self, message_id: int, post: dict[str, object]) -> None:
        channel_id = self._integer(post.get("channel_id"))
        if channel_id is None:
            return
        channel = self.bot.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except (discord.Forbidden, discord.HTTPException):
                return
        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            return
        try:
            message = await channel.fetch_message(message_id)
            if message.webhook_id is not None:
                replacement = await channel.send(
                    embed=self.build_post_embed(post),
                    view=RaidSignupView(),
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                async with self._lock:
                    current = self._posts.pop(str(message_id), None)
                    if current is not None:
                        current["message_id"] = replacement.id
                        self._posts[str(replacement.id)] = current
                        self._save_posts()
                try:
                    await message.delete()
                except (discord.Forbidden, discord.HTTPException) as exc:
                    LOGGER.warning(
                        "Replaced legacy webhook raid message %s with %s but could not delete the old message: %s",
                        message_id,
                        replacement.id,
                        exc,
                    )
                else:
                    LOGGER.info(
                        "Replaced legacy webhook raid message %s with editable bot message %s",
                        message_id,
                        replacement.id,
                    )
                return
            await message.edit(embed=self.build_post_embed(post), view=RaidSignupView())
        except discord.NotFound as exc:
            LOGGER.info("Raid message %s no longer exists: %s", message_id, exc)
            async with self._lock:
                if self._posts.pop(str(message_id), None) is not None:
                    self._save_posts()
        except (discord.Forbidden, discord.HTTPException) as exc:
            LOGGER.warning(
                "Could not refresh raid message %s (%s, code=%s): %s",
                message_id,
                type(exc).__name__,
                getattr(exc, "code", "unknown"),
                exc,
            )

    async def _live_refresh_loop(self) -> None:
        await self.bot.wait_until_ready()
        while not self.bot.is_closed():
            await asyncio.sleep(LIVE_REFRESH_SECONDS)
            now = datetime.now(timezone.utc)
            snapshot = list(self._posts.items())
            for message_id, post in snapshot:
                if str(post.get("status") or "active") != "active":
                    continue
                try:
                    created_at = datetime.fromisoformat(str(post.get("created_at", "")))
                    if created_at.tzinfo is None:
                        created_at = created_at.replace(tzinfo=timezone.utc)
                except ValueError:
                    continue
                age_seconds = (now - created_at).total_seconds()
                if age_seconds >= RAID_PURGE_SECONDS:
                    await self._purge_raid_message(int(message_id), post)
                    continue
                if age_seconds > LIVE_REFRESH_MAX_AGE_SECONDS:
                    continue
                stats_url = str(post.get("stats_url") or "")
                if not stats_url:
                    continue
                try:
                    live_state = await self._fetch_live_state(
                        stats_url,
                        self._integer(post.get("guild_id")),
                    )
                    async with self._lock:
                        current = self._posts.get(message_id)
                        if current is None:
                            continue
                        participants = [int(user_id) for user_id in current.get("participants", [])]
                        if live_state.get("player_detection_available"):
                            previous_detected = {
                                int(member_id)
                                for member_id in current.get(
                                    "detected_member_ids",
                                    (
                                        current.get("live_state", {}).get("clan_member_ids", [])
                                        if isinstance(current.get("live_state"), dict)
                                        else []
                                    ),
                                )
                            }
                            currently_detected = {
                                int(member_id)
                                for member_id in live_state.get("clan_member_ids", [])
                            }
                            dropped_members = previous_detected - currently_detected
                            participants = [
                                user_id
                                for user_id in participants
                                if user_id not in dropped_members
                            ]
                            for detected_member_id in currently_detected:
                                if detected_member_id not in participants:
                                    participants.append(detected_member_id)
                            current["detected_member_ids"] = list(currently_detected)
                        current["live_state"] = live_state
                        current["participants"] = participants
                        self._save_posts()
                        refreshed_post = dict(current)
                    await self._refresh_post_message(int(message_id), refreshed_post)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    LOGGER.exception("Unexpected error refreshing raid message %s", message_id)

    async def _scheduled_seed_loop(self) -> None:
        await self.bot.wait_until_ready()
        while not self.bot.is_closed():
            now = datetime.now(timezone.utc)
            due_message_ids: list[int] = []
            for message_id, post in list(self._posts.items()):
                if str(post.get("status") or "") != "scheduled_seed":
                    continue
                try:
                    scheduled_for = datetime.fromisoformat(str(post.get("scheduled_for") or ""))
                    if scheduled_for.tzinfo is None:
                        scheduled_for = scheduled_for.replace(tzinfo=timezone.utc)
                except ValueError:
                    LOGGER.warning("Scheduled seed %s has an invalid start time", message_id)
                    continue
                if scheduled_for <= now:
                    try:
                        due_message_ids.append(int(message_id))
                    except ValueError:
                        continue

            for message_id in due_message_ids:
                try:
                    await self._activate_scheduled_seed(message_id)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    LOGGER.exception("Unexpected error activating scheduled seed %s", message_id)

            await asyncio.sleep(SCHEDULED_SEED_CHECK_SECONDS)

    async def _activate_scheduled_seed(self, message_id: int) -> None:
        message_key = str(message_id)
        async with self._lock:
            current = self._posts.get(message_key)
            if current is None or str(current.get("status") or "") != "scheduled_seed":
                return
            current["status"] = "activating_seed"
            self._save_posts()
            post = dict(current)

        channel_id = self._integer(post.get("channel_id"))
        if channel_id is None:
            await self._restore_scheduled_seed_status(message_key)
            return

        channel = self.bot.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except discord.NotFound:
                await self._remove_scheduled_seed(message_key)
                return
            except (discord.Forbidden, discord.HTTPException):
                await self._restore_scheduled_seed_status(message_key)
                return
        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            await self._remove_scheduled_seed(message_key)
            return

        try:
            message = await channel.fetch_message(message_id)
        except discord.NotFound:
            await self._remove_scheduled_seed(message_key)
            LOGGER.info("Cancelled scheduled seed %s because its interest post was deleted", message_id)
            return
        except (discord.Forbidden, discord.HTTPException):
            await self._restore_scheduled_seed_status(message_key)
            return

        try:
            live_state = await self._fetch_live_state(
                HOME_SERVER_STATS_URL,
                self._integer(post.get("guild_id")),
            )
        except asyncio.CancelledError:
            await self._restore_scheduled_seed_status(message_key)
            raise
        except Exception:
            await self._restore_scheduled_seed_status(message_key)
            LOGGER.exception("Could not fetch live state for scheduled seed %s", message_id)
            return
        participants = [int(user_id) for user_id in post.get("participants", [])]
        afk_possible_ids = [
            int(user_id) for user_id in post.get("afk_possible", [])
        ]
        for user_id in afk_possible_ids:
            if user_id not in participants:
                participants.append(user_id)
        for member_id in live_state.get("clan_member_ids", []):
            detected_member_id = int(member_id)
            if detected_member_id not in participants:
                participants.append(detected_member_id)

        activated_at = datetime.now(timezone.utc)
        post.update(
            {
                "status": "active",
                "announcement": HOME_SERVER_ANNOUNCEMENT,
                "stats_url": HOME_SERVER_STATS_URL,
                "participants": participants,
                "created_at": activated_at.isoformat(),
                "live_state": live_state,
            }
        )
        if live_state.get("player_detection_available"):
            post["detected_member_ids"] = [
                int(member_id) for member_id in live_state.get("clan_member_ids", [])
            ]
        post.pop("scheduled_for", None)

        guild = message.guild
        max_upload_bytes = guild.filesize_limit if guild is not None else 8 * 1024 * 1024
        media_path = self._choose_raid_media(
            max_upload_bytes,
            allowed_extensions={".gif"},
        )
        if media_path is not None:
            media_extension = media_path.suffix.casefold()
            post["media_filename"] = media_path.name
            post["media_extension"] = media_extension
            post["media_attachment_name"] = f"raid_media{media_extension}"

        ping_everyone = self.everyone_ping_enabled()
        send_kwargs: dict[str, object] = {
            "content": "@everyone" if ping_everyone else None,
            "embed": self.build_post_embed(post),
            "view": RaidSignupView(),
            "allowed_mentions": discord.AllowedMentions(
                everyone=ping_everyone,
                users=False,
                roles=False,
                replied_user=False,
            ),
        }
        media_file = self._raid_media_file(post)
        if media_file is not None:
            send_kwargs["file"] = media_file
        elif post.get("media_filename"):
            post.pop("media_filename", None)
            post.pop("media_extension", None)
            post.pop("media_attachment_name", None)
            send_kwargs["embed"] = self.build_post_embed(post)

        try:
            live_message = await channel.send(**send_kwargs)
        except (discord.Forbidden, discord.HTTPException) as exc:
            if media_file is None:
                await self._restore_scheduled_seed_status(message_key)
                LOGGER.warning("Could not publish scheduled seed %s: %s", message_id, exc)
                return
            media_file.close()
            LOGGER.warning(
                "Could not upload scheduled seed media; retrying without it: %s",
                exc,
            )
            post.pop("media_filename", None)
            post.pop("media_extension", None)
            post.pop("media_attachment_name", None)
            send_kwargs.pop("file", None)
            send_kwargs["embed"] = self.build_post_embed(post)
            try:
                live_message = await channel.send(**send_kwargs)
            except (discord.Forbidden, discord.HTTPException):
                await self._restore_scheduled_seed_status(message_key)
                LOGGER.exception("Could not publish scheduled seed %s", message_id)
                return

        post["message_id"] = live_message.id
        accepted = False
        async with self._lock:
            current = self._posts.get(message_key)
            if current is not None and str(current.get("status") or "") == "activating_seed":
                self._posts.pop(message_key, None)
                self._posts[str(live_message.id)] = post
                self._save_posts()
                accepted = True

        if not accepted:
            try:
                await live_message.delete()
            except (discord.Forbidden, discord.HTTPException):
                LOGGER.warning("Could not remove an orphaned scheduled seed post %s", live_message.id)
            return

        try:
            await message.delete()
        except discord.NotFound:
            pass
        except (discord.Forbidden, discord.HTTPException):
            LOGGER.warning(
                "Live seed %s was published, but old interest post %s could not be deleted",
                live_message.id,
                message_id,
            )
        LOGGER.info(
            "Activated scheduled 7DR seed %s as live raid post %s",
            message_id,
            live_message.id,
        )

    async def _restore_scheduled_seed_status(self, message_key: str) -> None:
        async with self._lock:
            current = self._posts.get(message_key)
            if current is not None and str(current.get("status") or "") == "activating_seed":
                current["status"] = "scheduled_seed"
                self._save_posts()

    async def _remove_scheduled_seed(self, message_key: str) -> None:
        async with self._lock:
            if self._posts.pop(message_key, None) is not None:
                self._save_posts()

    async def _purge_raid_message(self, message_id: int, post: dict[str, object]) -> None:
        channel_id = self._integer(post.get("channel_id"))
        if channel_id is not None:
            channel = self.bot.get_channel(channel_id)
            if channel is None:
                try:
                    channel = await self.bot.fetch_channel(channel_id)
                except discord.NotFound:
                    channel = None
                except (discord.Forbidden, discord.HTTPException) as exc:
                    LOGGER.warning("Could not access channel to purge raid %s: %s", message_id, exc)
                    return
            if isinstance(channel, (discord.TextChannel, discord.Thread)):
                try:
                    message = await channel.fetch_message(message_id)
                    await message.delete()
                except discord.NotFound:
                    pass
                except (discord.Forbidden, discord.HTTPException) as exc:
                    LOGGER.warning("Could not purge raid message %s: %s", message_id, exc)
                    return

        async with self._lock:
            if self._posts.pop(str(message_id), None) is not None:
                self._save_posts()
        LOGGER.info("Purged raid message %s after 12 hours", message_id)

    def build_launcher_embed(self) -> discord.Embed:
        embed = discord.Embed(
            title="Server Raiding",
            description=(
                "Start a new server raid call below. You will be asked for the clan, "
                "an announcement, and an optional CRCON or Bifrost server stats link. "
                "Once a clan link is saved, you can leave the link blank next time.\n\n"
                "Use **Seed 7DR** to seed immediately or schedule a UK-time interest post."
            ),
            colour=discord.Colour.red(),
        )
        embed.set_footer(text="Use the button to create a new signup post.")
        return embed

    def build_post_embed(self, post: dict[str, object]) -> discord.Embed:
        clan_name = _safe_text(str(post.get("clan_name", "Unknown clan")), markdown=True)
        announcement = _safe_text(str(post.get("announcement", "")))
        stats_url = str(post.get("stats_url", ""))
        initiator_id = int(post.get("initiator_id", 0))
        participant_ids = [int(user_id) for user_id in post.get("participants", [])]
        afk_possible_ids = {
            int(user_id) for user_id in post.get("afk_possible", [])
        }
        description = announcement
        if stats_url:
            description = f"{description}\n\n[Server stats]({stats_url})"

        embed = discord.Embed(
            title=f"⚔️ {clan_name} Raid Call",
            description=description,
            colour=discord.Colour.orange(),
            timestamp=datetime.fromisoformat(str(post["created_at"])),
        )
        embed.add_field(
            name="Initiated by",
            value=f"<@{initiator_id}>",
            inline=True,
        )

        live_state = post.get("live_state")
        if isinstance(live_state, dict) and live_state.get("available"):
            map_name = str(live_state.get("map") or "").strip()
            if map_name and map_name.casefold() != "unknown":
                embed.add_field(name="Current Map", value=map_name, inline=True)
            players = live_state.get("players")
            max_players = live_state.get("max_players")
            if players is not None:
                player_text = str(players) if max_players is None else f"{players}/{max_players}"
                embed.add_field(name="Players", value=player_text, inline=True)
            time_remaining = self._duration_seconds(live_state.get("time_remaining_seconds"))
            if time_remaining is not None:
                embed.add_field(
                    name="Match Time Remaining",
                    value=self._format_duration(time_remaining),
                    inline=True,
                )

        detected_clan_members = {
            int(member_id)
            for member_id in live_state.get("clan_member_ids", [])
        } if isinstance(live_state, dict) else set()
        clan_member_sides = (
            live_state.get("clan_member_sides", {})
            if isinstance(live_state, dict)
            else {}
        )
        if not isinstance(clan_member_sides, dict):
            clan_member_sides = {}
        visible = participant_ids[:MAX_VISIBLE_RAIDERS]
        raider_lines: list[str] = []
        for user_id in visible:
            if user_id not in detected_clan_members:
                if user_id in afk_possible_ids:
                    raider_lines.append(f"💤 <@{user_id}> — AFK possible")
                else:
                    raider_lines.append(f"<@{user_id}>")
                continue
            side = str(clan_member_sides.get(str(user_id)) or "").strip()
            side_suffix = f" - {side}" if side else ""
            raider_lines.append(f"🗡️ <@{user_id}>{side_suffix}")
        hidden_count = len(participant_ids) - len(visible)
        if hidden_count:
            raider_lines.append(f"…and {hidden_count} more")
        embed.add_field(
            name=f"Raiders ({len(participant_ids)})",
            value="\n".join(raider_lines) or "No one has joined yet.",
            inline=False,
        )
        media_extension = str(post.get("media_extension") or "").casefold()
        media_attachment_name = str(post.get("media_attachment_name") or "").strip()
        if media_extension in RAID_EMBED_IMAGE_EXTENSIONS and media_attachment_name:
            embed.set_image(url=f"attachment://{media_attachment_name}")
        embed.set_footer(text="Click Join Raid to add your name.")
        return embed

    @staticmethod
    def build_scheduled_seed_embed(post: dict[str, object]) -> discord.Embed:
        initiator_id = int(post.get("initiator_id", 0))
        participant_ids = [int(user_id) for user_id in post.get("participants", [])]
        afk_possible_ids = [
            int(user_id) for user_id in post.get("afk_possible", [])
        ]
        scheduled_for = datetime.fromisoformat(str(post["scheduled_for"]))
        if scheduled_for.tzinfo is None:
            scheduled_for = scheduled_for.replace(tzinfo=timezone.utc)
        unix_time = int(scheduled_for.timestamp())
        visible = participant_ids[:MAX_VISIBLE_RAIDERS]
        interested_lines = [f"<@{user_id}>" for user_id in visible]
        hidden_count = len(participant_ids) - len(visible)
        if hidden_count:
            interested_lines.append(f"…and {hidden_count} more")
        visible_afk = afk_possible_ids[:MAX_VISIBLE_RAIDERS]
        afk_lines = [f"<@{user_id}>" for user_id in visible_afk]
        hidden_afk_count = len(afk_possible_ids) - len(visible_afk)
        if hidden_afk_count:
            afk_lines.append(f"…and {hidden_afk_count} more")

        embed = discord.Embed(
            title="🌱 7DR Seeding Interest",
            description=(
                "7DR server seeding is planned. Choose **I'm Interested** if you expect to join, "
                "or **AFK Possible** if you may be able to help while AFK. "
                "At the scheduled time this post will automatically become the live seeding call."
            ),
            colour=discord.Colour.green(),
            timestamp=datetime.fromisoformat(str(post["created_at"])),
        )
        embed.add_field(
            name="Starts",
            value=f"{_format_uk_time(scheduled_for)}\n<t:{unix_time}:R>",
            inline=True,
        )
        embed.add_field(name="Organised by", value=f"<@{initiator_id}>", inline=True)
        embed.add_field(
            name=f"Interested ({len(participant_ids)})",
            value="\n".join(interested_lines) or "No interest registered yet.",
            inline=False,
        )
        embed.add_field(
            name=f"AFK Possible ({len(afk_possible_ids)})",
            value="\n".join(afk_lines) or "No AFK possibilities registered yet.",
            inline=False,
        )
        embed.set_footer(
            text="Choose one interest option; both groups carry into the live seeding signup."
        )
        return embed

    async def _ongoing_raid_exists(self, stats_url: str, clan_name: str) -> bool:
        server_key = self._server_key(stats_url) if stats_url else ""
        clan_key = self._clan_key(clan_name)
        stale_message_ids: list[str] = []
        for message_id, post in list(self._posts.items()):
            post_url = str(post.get("stats_url") or "")
            same_server = bool(
                server_key and post_url and self._server_key(post_url) == server_key
            )
            same_clan = self._clan_key(str(post.get("clan_name") or "")) == clan_key
            if not same_server and not same_clan:
                continue
            channel_id = self._integer(post.get("channel_id"))
            if channel_id is None:
                stale_message_ids.append(message_id)
                continue
            channel = self.bot.get_channel(channel_id)
            if channel is None:
                try:
                    channel = await self.bot.fetch_channel(channel_id)
                except discord.NotFound:
                    stale_message_ids.append(message_id)
                    continue
                except (discord.Forbidden, discord.HTTPException):
                    return True
            if not isinstance(channel, (discord.TextChannel, discord.Thread)):
                stale_message_ids.append(message_id)
                continue
            try:
                await channel.fetch_message(int(message_id))
                return True
            except discord.NotFound:
                stale_message_ids.append(message_id)
            except (discord.Forbidden, discord.HTTPException):
                return True

        if stale_message_ids:
            async with self._lock:
                changed = False
                for message_id in stale_message_ids:
                    changed = self._posts.pop(message_id, None) is not None or changed
                if changed:
                    self._save_posts()
        return False

    def _cooldown_remaining(self) -> int:
        raw_timestamp = str(self._control_state.get("last_raid_created_at") or "")
        if not raw_timestamp:
            return 0
        try:
            created_at = datetime.fromisoformat(raw_timestamp)
            if created_at.tzinfo is None:
                created_at = created_at.replace(tzinfo=timezone.utc)
        except ValueError:
            return 0
        elapsed = (datetime.now(timezone.utc) - created_at).total_seconds()
        return max(0, int(GLOBAL_RAID_COOLDOWN_SECONDS - elapsed + 0.999))

    async def create_scheduled_seed(
        self,
        interaction: discord.Interaction,
        *,
        scheduled_for: datetime,
    ) -> None:
        if not self.can_initiate_raid(interaction.user):
            await interaction.followup.send(
                f"Only members with one of these roles ({RAID_INITIATOR_ROLE_LABEL}) can schedule seeding.",
                ephemeral=True,
            )
            return
        if interaction.channel is None:
            await interaction.followup.send(
                "The seeding channel is unavailable.",
                ephemeral=True,
            )
            return

        async with self._creation_lock:
            if await self._ongoing_raid_exists(HOME_SERVER_STATS_URL, HOME_CLAN_NAME):
                await interaction.followup.send(
                    "A 7DR seed or scheduled seeding post is already active.",
                    ephemeral=True,
                )
                return
            cooldown_remaining = (
                0
                if self.can_bypass_raid_cooldown(interaction.user)
                else self._cooldown_remaining()
            )
            if cooldown_remaining:
                minutes, seconds = divmod(cooldown_remaining, 60)
                await interaction.followup.send(
                    f"Raid calls have a global 5-minute cooldown. Try again in {minutes}:{seconds:02d}.",
                    ephemeral=True,
                )
                return

            created_at = datetime.now(timezone.utc)
            post: dict[str, object] = {
                "status": "scheduled_seed",
                "guild_id": interaction.guild_id,
                "channel_id": interaction.channel_id,
                "initiator_id": interaction.user.id,
                "clan_name": HOME_CLAN_NAME,
                "announcement": "Register your interest for scheduled 7DR seeding.",
                "stats_url": HOME_SERVER_STATS_URL,
                "participants": [interaction.user.id],
                "afk_possible": [],
                "created_at": created_at.isoformat(),
                "scheduled_for": scheduled_for.astimezone(timezone.utc).isoformat(),
                "live_state": {},
            }
            ping_everyone = self.everyone_ping_enabled()
            try:
                message = await interaction.channel.send(
                    content="@everyone" if ping_everyone else None,
                    embed=self.build_scheduled_seed_embed(post),
                    view=ScheduledSeedSignupView(),
                    allowed_mentions=discord.AllowedMentions(
                        everyone=ping_everyone,
                        users=False,
                        roles=False,
                        replied_user=False,
                    ),
                )
            except (discord.Forbidden, discord.HTTPException):
                LOGGER.exception("Could not create scheduled 7DR seed interest post")
                await interaction.followup.send(
                    "Discord could not create the seeding interest post.",
                    ephemeral=True,
                )
                return

            post["message_id"] = message.id
            async with self._lock:
                self._posts[str(message.id)] = post
                self._save_posts()
            self._control_state["last_raid_created_at"] = created_at.isoformat()
            self._save_control_state()

        unix_time = int(scheduled_for.timestamp())
        await interaction.followup.send(
            f"Seeding interest post created for **{_format_uk_time(scheduled_for)}** "
            f"(<t:{unix_time}:R>).",
            ephemeral=True,
        )

    async def create_post(
        self,
        interaction: discord.Interaction,
        *,
        clan_name: str,
        announcement: str,
        stats_url: str,
    ) -> None:
        if not self.can_initiate_raid(interaction.user):
            await interaction.followup.send(
                f"Only members with one of these roles ({RAID_INITIATOR_ROLE_LABEL}) can initiate a raid.",
                ephemeral=True,
            )
            return

        async with self._creation_lock:
            if await self._ongoing_raid_exists(stats_url, clan_name):
                await interaction.followup.send("Ongoing raid already called", ephemeral=True)
                return
            cooldown_remaining = (
                0
                if self.can_bypass_raid_cooldown(interaction.user)
                else self._cooldown_remaining()
            )
            if cooldown_remaining:
                minutes, seconds = divmod(cooldown_remaining, 60)
                await interaction.followup.send(
                    f"Raid calls have a global 5-minute cooldown. Try again in {minutes}:{seconds:02d}.",
                    ephemeral=True,
                )
                return

            await self._create_post_unchecked(
                interaction,
                clan_name=clan_name,
                announcement=announcement,
                stats_url=stats_url,
            )
            self._control_state["last_raid_created_at"] = datetime.now(timezone.utc).isoformat()
            self._save_control_state()

    async def _create_post_unchecked(
        self,
        interaction: discord.Interaction,
        *,
        clan_name: str,
        announcement: str,
        stats_url: str,
    ) -> None:
        if stats_url:
            self.resolve_clan_stats_url(clan_name, stats_url)
        created_at = datetime.now(timezone.utc).isoformat()
        post: dict[str, object] = {
            "guild_id": interaction.guild_id,
            "channel_id": interaction.channel_id,
            "initiator_id": interaction.user.id,
            "clan_name": clan_name.strip(),
            "announcement": announcement.strip(),
            "stats_url": stats_url,
            "participants": [interaction.user.id],
            "created_at": created_at,
        }
        max_upload_bytes = (
            interaction.guild.filesize_limit
            if interaction.guild is not None
            else 8 * 1024 * 1024
        )
        media_path = self._choose_raid_media(max_upload_bytes)
        if media_path is not None:
            media_extension = media_path.suffix.casefold()
            post["media_filename"] = media_path.name
            post["media_extension"] = media_extension
            post["media_attachment_name"] = f"raid_media{media_extension}"
        if stats_url:
            post["live_state"] = await self._fetch_live_state(stats_url, interaction.guild_id)
        else:
            post["live_state"] = {}
        participants = [int(user_id) for user_id in post["participants"]]
        for member_id in post["live_state"].get("clan_member_ids", []):
            detected_member_id = int(member_id)
            if detected_member_id not in participants:
                participants.append(detected_member_id)
        if post["live_state"].get("player_detection_available"):
            post["detected_member_ids"] = [
                int(member_id)
                for member_id in post["live_state"].get("clan_member_ids", [])
            ]
        post["participants"] = participants
        if interaction.channel is None:
            raise RuntimeError("Raid channel is unavailable")
        ping_everyone = self.everyone_ping_enabled()
        send_kwargs: dict[str, object] = {
            "content": "@everyone" if ping_everyone else None,
            "embed": self.build_post_embed(post),
            "view": RaidSignupView(),
            "allowed_mentions": discord.AllowedMentions(
                everyone=ping_everyone,
                users=False,
                roles=False,
                replied_user=False,
            ),
        }
        media_file = self._raid_media_file(post)
        if media_file is not None:
            send_kwargs["file"] = media_file
        elif post.get("media_filename"):
            post.pop("media_filename", None)
            post.pop("media_extension", None)
            post.pop("media_attachment_name", None)
            send_kwargs["embed"] = self.build_post_embed(post)
        try:
            message = await interaction.channel.send(**send_kwargs)
        except discord.Forbidden:
            raise
        except discord.HTTPException as exc:
            if media_file is None:
                raise
            media_file.close()
            LOGGER.warning("Could not upload raid media; creating raid without it: %s", exc)
            post.pop("media_filename", None)
            post.pop("media_extension", None)
            post.pop("media_attachment_name", None)
            send_kwargs.pop("file", None)
            send_kwargs["embed"] = self.build_post_embed(post)
            message = await interaction.channel.send(**send_kwargs)
        post["message_id"] = message.id
        async with self._lock:
            self._posts[str(message.id)] = post
            self._save_posts()
        await interaction.followup.send("Raid post created.", ephemeral=True)

    async def update_signup(
        self,
        interaction: discord.Interaction,
        *,
        joining: bool,
        afk_possible: bool = False,
    ) -> None:
        if interaction.message is None:
            await interaction.response.send_message("I could not identify this signup post.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        message_id = str(interaction.message.id)
        changed = False

        async with self._lock:
            post = self._posts.get(message_id)
            if post is None:
                await interaction.followup.send("This raid post is no longer active.", ephemeral=True)
                return
            status = str(post.get("status") or "active")
            if status == "activating_seed":
                await interaction.followup.send(
                    "This scheduled seed is starting now. Please try the live signup in a moment.",
                    ephemeral=True,
                )
                return

            participants = [int(user_id) for user_id in post.get("participants", [])]
            afk_possible_ids = [
                int(user_id) for user_id in post.get("afk_possible", [])
            ]
            user_id = interaction.user.id
            scheduled = status == "scheduled_seed"

            if scheduled and afk_possible:
                if user_id in participants:
                    participants.remove(user_id)
                    changed = True
                if user_id not in afk_possible_ids:
                    afk_possible_ids.append(user_id)
                    changed = True
            elif joining:
                if user_id in afk_possible_ids:
                    afk_possible_ids.remove(user_id)
                    changed = True
                if user_id not in participants:
                    participants.append(user_id)
                    changed = True
            else:
                if user_id in participants:
                    participants.remove(user_id)
                    changed = True
                if user_id in afk_possible_ids:
                    afk_possible_ids.remove(user_id)
                    changed = True

            post["participants"] = participants
            post["afk_possible"] = afk_possible_ids
            if changed:
                self._save_posts()
            embed = (
                self.build_scheduled_seed_embed(post)
                if scheduled
                else self.build_post_embed(post)
            )
            view: discord.ui.View = (
                ScheduledSeedSignupView() if scheduled else RaidSignupView()
            )

        if changed:
            try:
                await interaction.message.edit(embed=embed, view=view)
            except discord.HTTPException:
                LOGGER.exception("Could not update raid message %s", message_id)
                await interaction.followup.send("Your signup was saved, but I could not refresh the embed.", ephemeral=True)
                return

        if joining and scheduled and afk_possible:
            response = (
                "You are registered as **AFK Possible** for this seed."
                if changed
                else "You are already registered as **AFK Possible**."
            )
        elif joining and scheduled:
            response = (
                "Your seeding interest is registered."
                if changed
                else "You are already registered as interested."
            )
        elif not joining and scheduled:
            response = (
                "Your seeding interest has been withdrawn."
                if changed
                else "You were not registered as interested."
            )
        elif joining:
            response = "You have joined this raid." if changed else "You are already on this raid."
        else:
            response = "You have left this raid." if changed else "You were not signed up for this raid."
        await interaction.followup.send(response, ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Raid(bot))
