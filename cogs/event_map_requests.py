from __future__ import annotations

import asyncio
import json
import logging
import time
import unicodedata
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import discord
from discord.ext import commands

from config.hll_API_config import configured_servers
from clan_t17_lookup import ClanT17Lookup
from data_paths import data_path
from hll_API_backend import HLLBackendError, get_hll_backend_client
from state_io import atomic_json_dump


LOGGER = logging.getLogger("EventMapRequests")

REQUEST_CHANNEL_ID = 1530939155067174933
APPROVAL_CHANNEL_ID = 1279831955935854712
MAP_APPROVER_ROLE_ID = 1279832920479109160
PUBLIC_BACKEND_NAME = "server_2"
MAP_SERVER_OPTIONS = {
    PUBLIC_BACKEND_NAME: "Public",
}
ADMIN_CAM_SERVER_OPTIONS = {
    "server_2": "Public",
}
T17_ROLE_NAME = "131st Infantry Brigade"
MAP_CACHE_MAX_AGE = timedelta(hours=4)
SELECT_PAGE_SIZE = 25
PANEL_HISTORY_LIMIT = 2
MAP_FLIP_DELAY_SECONDS = 90
MAP_LOAD_CHECK_INTERVAL_SECONDS = 30
MAP_LOAD_RECHECKS = 6
PLAYER_CHECK_INTERVAL_SECONDS = 30

PANEL_STATE_PATH = Path(data_path("event_map_request_panel.json"))
REQUEST_STATE_PATH = Path(data_path("event_map_requests.json"))
MAP_CACHE_PATH = Path(data_path("crcon_map_catalogue.json"))
SECTOR_CACHE_PATH = Path(data_path("crcon_sector_catalogue.json"))


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        LOGGER.warning("Could not load %s", path, exc_info=True)
        return {}
    return data if isinstance(data, dict) else {}


def _clean_map(raw_map: dict[str, Any]) -> dict[str, str] | None:
    rcon_name = str(raw_map.get("mapRconName") or "").strip()
    friendly_name = str(raw_map.get("mapFriendlyName") or "").strip()
    if not rcon_name or not friendly_name:
        return None
    return {
        "friendly_name": friendly_name,
        "rcon_name": rcon_name,
        "game_mode": str(raw_map.get("gameMode") or "").strip(),
        "time_of_day": str(raw_map.get("timeOfDay") or "").strip(),
        "faction_1": str(raw_map.get("faction1") or "").strip(),
        "faction_2": str(raw_map.get("faction2") or "").strip(),
        "image_url": str(raw_map.get("mapImageUrl") or "").strip(),
    }


def _variant_label(map_data: dict[str, str]) -> str:
    parts = [
        value
        for value in (map_data.get("game_mode"), map_data.get("time_of_day"))
        if value
    ]
    return " • ".join(parts) or map_data["rcon_name"]


class EventMapPanelView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Request a Map",
        emoji="🗺️",
        style=discord.ButtonStyle.primary,
        custom_id="event_map:open_request",
    )
    async def request_map(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await interaction.response.send_message(
            "Choose which server you want to request a map for:",
            view=MapServerView(),
            ephemeral=True,
        )

    @discord.ui.button(
        label="Request Admin Cam Access",
        style=discord.ButtonStyle.primary,
        custom_id="event_map:request_admin_cam",
    )
    async def request_admin_cam(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await interaction.response.send_message(
            "Choose which server you need admin cam access on:",
            view=AdminCamServerView(),
            ephemeral=True,
        )

    @discord.ui.button(
        label="Show My T17 ID",
        style=discord.ButtonStyle.secondary,
        custom_id="event_map:show_t17_id",
    )
    async def show_t17_id(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        cog = interaction.client.get_cog("EventMapRequests")
        if not isinstance(cog, EventMapRequests):
            await interaction.response.send_message(
                "The event map request tool is unavailable.",
                ephemeral=True,
            )
            return
        await cog.show_t17_id(interaction)


class AdminCamServerSelect(discord.ui.Select):
    def __init__(self) -> None:
        super().__init__(
            placeholder="Choose Public…",
            min_values=1,
            max_values=1,
            options=[
                discord.SelectOption(label=label, value=server_name)
                for server_name, label in configured_servers(ADMIN_CAM_SERVER_OPTIONS).items()
            ],
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        server_name = self.values[0]
        server_label = ADMIN_CAM_SERVER_OPTIONS[server_name]
        await interaction.response.send_modal(
            AdminCamRequestModal(
                server_name=server_name,
                server_label=server_label,
            )
        )


class AdminCamServerView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=180)
        self.add_item(AdminCamServerSelect())


class MapServerSelect(discord.ui.Select):
    def __init__(self) -> None:
        super().__init__(
            placeholder="Choose server...",
            min_values=1,
            max_values=1,
            options=[
                discord.SelectOption(label=label, value=server_name)
                for server_name, label in configured_servers(MAP_SERVER_OPTIONS).items()
            ],
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        cog = interaction.client.get_cog("EventMapRequests")
        if not isinstance(cog, EventMapRequests):
            await interaction.response.send_message(
                "The map request tool is unavailable.",
                ephemeral=True,
            )
            return
        server_name = self.values[0]
        server_label = MAP_SERVER_OPTIONS[server_name]
        await interaction.response.defer(ephemeral=True, thinking=True)
        await cog.open_map_picker(
            interaction,
            server_name=server_name,
            server_label=server_label,
        )


class MapServerView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=180)
        self.add_item(MapServerSelect())


class AdminCamRequestModal(discord.ui.Modal, title="Request Admin Cam Access"):
    duration_hours = discord.ui.TextInput(
        label="Duration in hours (1–168)",
        placeholder="24",
        default="24",
        min_length=1,
        max_length=3,
        required=True,
    )

    def __init__(self, *, server_name: str, server_label: str) -> None:
        super().__init__()
        self.server_name = server_name
        self.server_label = server_label

    async def on_submit(self, interaction: discord.Interaction) -> None:
        cog = interaction.client.get_cog("EventMapRequests")
        if not isinstance(cog, EventMapRequests):
            await interaction.response.send_message(
                "The event map request tool is unavailable.",
                ephemeral=True,
            )
            return
        try:
            duration_hours = int(str(self.duration_hours.value).strip())
        except ValueError:
            await interaction.response.send_message(
                "Duration must be a whole number from 1 to 168 hours.",
                ephemeral=True,
            )
            return
        if not 1 <= duration_hours <= 168:
            await interaction.response.send_message(
                "Duration must be between 1 and 168 hours.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        await cog.create_admin_cam_request(
            interaction,
            duration_hours=duration_hours,
            server_name=self.server_name,
            server_label=self.server_label,
        )


class BaseMapSelect(discord.ui.Select):
    def __init__(
        self,
        cog: "EventMapRequests",
        maps_by_name: dict[str, list[dict[str, str]]],
        page: int,
    ) -> None:
        self.cog = cog
        self.maps_by_name = maps_by_name
        self.base_names = sorted(maps_by_name, key=str.casefold)
        page_start = page * SELECT_PAGE_SIZE
        page_end = page_start + SELECT_PAGE_SIZE
        options = [
            discord.SelectOption(
                label=name[:100],
                value=str(index),
                description=f"{len(maps_by_name[name])} available variant(s)"[:100],
            )
            for index, name in enumerate(
                self.base_names[page_start:page_end],
                start=page_start,
            )
        ]
        super().__init__(
            placeholder="Choose a map…",
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        index = int(self.values[0])
        base_name = self.base_names[index]
        variants = self.maps_by_name[base_name]
        await interaction.response.edit_message(
            content=MapVariantView.prompt(base_name, variants, page=0),
            view=MapVariantView(self.cog, base_name, variants, page=0),
        )


class BaseMapView(discord.ui.View):
    def __init__(
        self,
        cog: "EventMapRequests",
        maps_by_name: dict[str, list[dict[str, str]]],
        *,
        page: int = 0,
    ) -> None:
        super().__init__(timeout=180)
        self.cog = cog
        self.maps_by_name = maps_by_name
        self.page_count = max(
            1,
            (len(maps_by_name) + SELECT_PAGE_SIZE - 1) // SELECT_PAGE_SIZE,
        )
        self.page = max(0, min(page, self.page_count - 1))
        self.add_item(BaseMapSelect(cog, maps_by_name, self.page))
        self.previous_page.disabled = self.page == 0
        self.next_page.disabled = self.page >= self.page_count - 1

    @staticmethod
    def prompt(maps_by_name: dict[str, list[dict[str, str]]], page: int) -> str:
        page_count = max(
            1,
            (len(maps_by_name) + SELECT_PAGE_SIZE - 1) // SELECT_PAGE_SIZE,
        )
        return f"Choose the base map you would like to request — page {page + 1}/{page_count}:"

    @discord.ui.button(
        label="Previous",
        emoji="⬅️",
        style=discord.ButtonStyle.secondary,
        row=1,
    )
    async def previous_page(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        page = max(0, self.page - 1)
        await interaction.response.edit_message(
            content=self.prompt(self.maps_by_name, page),
            view=BaseMapView(self.cog, self.maps_by_name, page=page),
        )

    @discord.ui.button(
        label="Next",
        emoji="➡️",
        style=discord.ButtonStyle.secondary,
        row=1,
    )
    async def next_page(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        page = min(self.page_count - 1, self.page + 1)
        await interaction.response.edit_message(
            content=self.prompt(self.maps_by_name, page),
            view=BaseMapView(self.cog, self.maps_by_name, page=page),
        )


class MapVariantSelect(discord.ui.Select):
    def __init__(
        self,
        cog: "EventMapRequests",
        variants: list[dict[str, str]],
        page: int,
    ) -> None:
        self.cog = cog
        self.variants = variants
        page_start = page * SELECT_PAGE_SIZE
        page_end = page_start + SELECT_PAGE_SIZE
        options = []
        for index, map_data in enumerate(
            variants[page_start:page_end],
            start=page_start,
        ):
            label = _variant_label(map_data)
            description = map_data["rcon_name"]
            factions = " vs ".join(
                value
                for value in (map_data.get("faction_1"), map_data.get("faction_2"))
                if value
            )
            if factions:
                description = f"{description} • {factions}"
            options.append(
                discord.SelectOption(
                    label=label[:100],
                    value=str(index),
                    description=description[:100],
                )
            )
        super().__init__(
            placeholder="Choose the map mode and time…",
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        map_data = self.variants[int(self.values[0])]
        if map_data.get("server_name") != PUBLIC_BACKEND_NAME:
            await self.cog.create_request(interaction, map_data)
            return
        try:
            midpoints = await self.cog._midpoint_options(map_data)
        except HLLBackendError:
            await interaction.followup.send(
                "The midpoint catalogue is unavailable. You can still request a normal map change.",
                view=MidpointView(self.cog, map_data, []), ephemeral=True,
            )
            return
        if not midpoints:
            await self.cog.create_request(interaction, map_data)
            return
        await interaction.followup.send(
            "Choose Sector 3 (the midpoint). The other four sectors will be random. "
            "Choose Any midpoint for a normal map change.",
            view=MidpointView(self.cog, map_data, midpoints), ephemeral=True,
        )


class MidpointSelect(discord.ui.Select):
    def __init__(self, cog: "EventMapRequests", map_data: dict[str, str], midpoints: list[str]):
        self.cog = cog
        self.map_data = map_data
        self.midpoints = midpoints
        super().__init__(placeholder="Choose the midpoint (Sector 3)…", options=[
            discord.SelectOption(label="Any midpoint (normal map change)", value="any"),
            *[discord.SelectOption(label=name[:100], value=str(index)) for index, name in enumerate(midpoints)],
        ])

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        midpoint = "" if self.values[0] == "any" else self.midpoints[int(self.values[0])]
        await self.cog.create_request(interaction, {**self.map_data, "midpoint": midpoint})


class MidpointView(discord.ui.View):
    def __init__(self, cog: "EventMapRequests", map_data: dict[str, str], midpoints: list[str]):
        super().__init__(timeout=180)
        self.add_item(MidpointSelect(cog, map_data, midpoints))


class MapVariantView(discord.ui.View):
    def __init__(
        self,
        cog: "EventMapRequests",
        base_name: str,
        variants: list[dict[str, str]],
        *,
        page: int = 0,
    ) -> None:
        super().__init__(timeout=180)
        self.cog = cog
        self.base_name = base_name
        self.variants = variants
        self.page_count = max(
            1,
            (len(variants) + SELECT_PAGE_SIZE - 1) // SELECT_PAGE_SIZE,
        )
        self.page = max(0, min(page, self.page_count - 1))
        self.add_item(MapVariantSelect(cog, variants, self.page))
        self.previous_page.disabled = self.page == 0
        self.next_page.disabled = self.page >= self.page_count - 1

    @staticmethod
    def prompt(base_name: str, variants: list[dict[str, str]], page: int) -> str:
        page_count = max(
            1,
            (len(variants) + SELECT_PAGE_SIZE - 1) // SELECT_PAGE_SIZE,
        )
        escaped_name = discord.utils.escape_markdown(base_name)
        return (
            f"Choose the exact **{escaped_name}** variant "
            f"— page {page + 1}/{page_count}:"
        )

    @discord.ui.button(
        label="Previous",
        emoji="⬅️",
        style=discord.ButtonStyle.secondary,
        row=1,
    )
    async def previous_page(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        page = max(0, self.page - 1)
        await interaction.response.edit_message(
            content=self.prompt(self.base_name, self.variants, page),
            view=MapVariantView(
                self.cog,
                self.base_name,
                self.variants,
                page=page,
            ),
        )

    @discord.ui.button(
        label="Next",
        emoji="➡️",
        style=discord.ButtonStyle.secondary,
        row=1,
    )
    async def next_page(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        page = min(self.page_count - 1, self.page + 1)
        await interaction.response.edit_message(
            content=self.prompt(self.base_name, self.variants, page),
            view=MapVariantView(
                self.cog,
                self.base_name,
                self.variants,
                page=page,
            ),
        )


class RequestApprovalView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Approve Request",
        emoji="✅",
        style=discord.ButtonStyle.success,
        custom_id="event_map:approve",
    )
    async def approve(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        cog = interaction.client.get_cog("EventMapRequests")
        if not isinstance(cog, EventMapRequests):
            await interaction.response.send_message("The request tool is unavailable.", ephemeral=True)
            return
        await cog.resolve_request(interaction, approved=True)

    @discord.ui.button(
        label="Deny",
        emoji="❌",
        style=discord.ButtonStyle.danger,
        custom_id="event_map:deny",
    )
    async def deny(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        cog = interaction.client.get_cog("EventMapRequests")
        if not isinstance(cog, EventMapRequests):
            await interaction.response.send_message("The request tool is unavailable.", ephemeral=True)
            return
        await cog.resolve_request(interaction, approved=False)


class EventMapRequests(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._panel_state = _read_json(PANEL_STATE_PATH)
        self._requests = _read_json(REQUEST_STATE_PATH)
        recovered_request = False
        for request in self._requests.values():
            if not isinstance(request, dict):
                continue
            # Retire old approvals instead of applying them to a different server.
            if request.get("status") in {"pending", "processing", "waiting_for_players"} and (
                request.get("server_name") not in MAP_SERVER_OPTIONS
            ):
                request["status"] = "cancelled"
                request["resolved_at"] = datetime.now(timezone.utc).isoformat()
                recovered_request = True
            if request.get("status") == "processing":
                request["status"] = "pending"
                recovered_request = True
        if recovered_request:
            atomic_json_dump(
                REQUEST_STATE_PATH,
                self._requests,
                indent=2,
                ensure_ascii=False,
            )
        self._request_lock = asyncio.Lock()
        self._map_lock = asyncio.Lock()
        self._sector_lock = asyncio.Lock()
        self._server_map_locks: dict[str, asyncio.Lock] = {}
        self._t17_lookup = ClanT17Lookup(logger=LOGGER)
        self._panel_view = EventMapPanelView()
        self._approval_view = RequestApprovalView()
        self.bot.add_view(self._panel_view)
        self.bot.add_view(self._approval_view)
        self._panel_task = self.bot.loop.create_task(self._ensure_panel())
        self._deferred_map_task = self.bot.loop.create_task(self._watch_deferred_maps())

    def cog_unload(self) -> None:
        self._panel_task.cancel()
        self._deferred_map_task.cancel()

    @staticmethod
    def _resolved_timestamp(request: dict[str, Any]) -> datetime:
        raw_timestamp = str(request.get("resolved_at") or request.get("created_at") or "")
        try:
            timestamp = datetime.fromisoformat(raw_timestamp)
        except ValueError:
            return datetime(1970, 1, 1, tzinfo=timezone.utc)
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        return timestamp.astimezone(timezone.utc)

    def _recent_decision_lines(self) -> list[str]:
        resolved_requests = [
            request
            for request in self._requests.values()
            if isinstance(request, dict)
            and str(request.get("status")) in {"approved", "denied"}
        ]
        resolved_requests.sort(key=self._resolved_timestamp, reverse=True)

        lines: list[str] = []
        for request in resolved_requests[:PANEL_HISTORY_LIMIT]:
            requester_id = int(request.get("requester_id") or 0)
            resolver_id = int(request.get("resolved_by") or 0)
            timestamp = int(self._resolved_timestamp(request).timestamp())
            status = str(request.get("status"))
            if str(request.get("request_type") or "map") == "admin_cam":
                duration = int(request.get("duration_hours") or 0)
                server_label = discord.utils.escape_markdown(
                    str(request.get("server_label") or "Public")
                )
                if status == "approved":
                    expires_at = int(float(request.get("expires_at") or 0))
                    expiry = f" Access expires <t:{expires_at}:R>." if expires_at else ""
                    decision = (
                        f"✅ <@{requester_id}> your **{server_label}** admin cam request for "
                        f"**{duration} hour(s)** was approved.{expiry}"
                    )
                else:
                    decision = (
                        f"❌ <@{requester_id}> your **{server_label}** admin cam request for "
                        f"**{duration} hour(s)** was denied."
                    )
            else:
                friendly_name = discord.utils.escape_markdown(
                    str(request.get("friendly_name") or "Unknown map")
                )
                if request.get("midpoint"):
                    friendly_name += " / " + discord.utils.escape_markdown(str(request["midpoint"]))
                variant = discord.utils.escape_markdown(_variant_label(request))
                server_label = discord.utils.escape_markdown(
                    str(request.get("server_label") or "Public")
                )
                if status == "approved":
                    decision = (
                        f"✅ <@{requester_id}> your **{server_label}** server map request was approved. "
                        f"Changing now to **{friendly_name} — {variant}**."
                    )
                else:
                    decision = (
                        f"❌ <@{requester_id}> your **{server_label}** server map request for "
                        f"**{friendly_name} — {variant}** was denied."
                    )
            lines.append(f"{decision} By <@{resolver_id}> • <t:{timestamp}:R>")
        return lines

    def build_panel_embed(self) -> discord.Embed:
        servers = " or ".join(f"**{label}**" for label in configured_servers(MAP_SERVER_OPTIONS).values())
        embed = discord.Embed(
            title="7DR Map & Admin Cam Requests",
            colour=discord.Colour.blue(),
            description=(
                f"Use this panel to request a scouting map or temporary admin cam access on {servers}.\n\n"
                "For a map request, choose the map, game mode, and time-of-day variant. "
                "Public requests can also choose the midpoint (Sector 3); the other sectors are random. "
                "You can request a midpoint on an empty server. Once approved, it waits for a player to join. "
                "For admin cam, choose the server and how long you need access.\n\n"
                + "Use **Show My T17 ID** to view your stored HLL T17 ID and profile links.\n\n"
                "Every request requires staff approval. Plain map changes run immediately on approval, "
                "while approved admin cam requests receive temporary Spectator access."
            ),
        )
        decision_lines = self._recent_decision_lines()
        embed.add_field(
            name="Last 2 approvals/rejections",
            value=(
                "\n\n".join(decision_lines)[:1024]
                if decision_lines
                else "No requests have been resolved yet."
            ),
            inline=False,
        )
        embed.set_footer(
            text="One pending map request and one admin cam request per server, per member."
        )
        return embed

    async def show_t17_id(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "This button can only be used in a server.",
                ephemeral=True,
            )
            return

        resolved = self._t17_lookup.get_resolved_member(
            guild.id,
            interaction.user.id,
            role_name=T17_ROLE_NAME,
        )
        if not isinstance(resolved, dict):
            await interaction.response.send_message(
                "I do not have a stored T17 record for you right now. If this looks wrong, contact an admin.",
                ephemeral=True,
            )
            return

        lines: list[str] = []
        display = resolved.get("display_name")
        username = resolved.get("username")
        global_name = resolved.get("global_name")
        t17_id = str(resolved.get("t17_id") or "").strip()
        if display:
            lines.append(f"Display name: {display}")
        if username:
            lines.append(f"Username: {username}")
        if global_name:
            lines.append(f"Global name: {global_name}")
        if t17_id:
            lines.extend(
                [
                    f"T17 ID: {t17_id}",
                    f"HLL Records: https://hllrecords.com/profiles/{t17_id}",
                ]
            )
        else:
            lines.append("T17 ID: none")
        lines.extend(["", "Is this wrong? Contact an admin."])
        await interaction.response.send_message("\n".join(lines), ephemeral=True)

    @staticmethod
    def _can_approve(member: discord.abc.User) -> bool:
        return isinstance(member, discord.Member) and (
            member.guild_permissions.administrator
            or member.guild_permissions.manage_guild
            or any(role.id == MAP_APPROVER_ROLE_ID for role in member.roles)
        )

    @staticmethod
    def _request_embed(request: dict[str, Any]) -> discord.Embed:
        status = str(request.get("status") or "pending")
        request_type = str(request.get("request_type") or "map")
        colours = {
            "pending": discord.Colour.orange(),
            "processing": discord.Colour.gold(),
            "waiting_for_players": discord.Colour.gold(),
            "approved": discord.Colour.green(),
            "denied": discord.Colour.red(),
        }
        if request_type == "admin_cam":
            titles = {
                "pending": "🎥 Admin Cam Access Request",
                "processing": "⏳ Admin Cam Access Request",
                "approved": "✅ Admin Cam Access Granted",
                "denied": "❌ Admin Cam Access Request Denied",
            }
        else:
            server_label = str(request.get("server_label") or "Public")
            titles = {
                "pending": f"🗺️ {server_label} Map Change Request",
                "processing": f"⏳ {server_label} Map Change Request",
                "approved": f"✅ {server_label} Map Changed",
                "denied": f"❌ {server_label} Map Request Denied",
            }
            if request.get("midpoint"):
                titles["approved"] = f"✅ {server_label} Midpoint Applied"
            titles["waiting_for_players"] = f"⏳ {server_label} Midpoint Waiting for Players"
        embed = discord.Embed(
            title=titles.get(status, titles["pending"]),
            colour=colours.get(status, colours["pending"]),
            timestamp=datetime.fromisoformat(str(request["created_at"])),
        )
        embed.add_field(name="Requested by", value=f"<@{int(request['requester_id'])}>", inline=True)
        if request_type == "admin_cam":
            embed.add_field(
                name="Duration",
                value=f"{int(request.get('duration_hours') or 0)} hour(s)",
                inline=True,
            )
            embed.add_field(
                name="Server",
                value=str(request.get("server_label") or "Public"),
                inline=True,
            )
            embed.add_field(
                name=str(request.get("identity_label") or "T17 ID"),
                value=f"`{str(request.get('player_id') or 'unresolved')}`",
                inline=False,
            )
            expires_at = int(float(request.get("expires_at") or 0))
            if status == "approved" and expires_at:
                embed.add_field(
                    name="Access expires",
                    value=f"<t:{expires_at}:F> (<t:{expires_at}:R>)",
                    inline=False,
                )
        else:
            embed.add_field(
                name="Server",
                value=str(request.get("server_label") or "Public"),
                inline=True,
            )
            embed.add_field(name="Map", value=str(request["friendly_name"]), inline=True)
            embed.add_field(name="Variant", value=_variant_label(request), inline=True)
            embed.add_field(name="Running map (last checked)", value=str(request.get("running_map") or "Unknown"), inline=True)
            player_count = request.get("player_count")
            embed.add_field(name="Players online (last checked)", value=str(player_count) if player_count is not None else "Unknown", inline=True)
            if request.get("server_checked_at"):
                embed.add_field(name="Server checked", value=f"<t:{int(request['server_checked_at'])}:R>", inline=True)
            if request.get("midpoint"):
                embed.add_field(name="Midpoint (Sector 3)", value=str(request["midpoint"]), inline=True)
                embed.add_field(
                    name="Layout",
                    value="Sector 3 is fixed. The other four sectors are random. Applying the layout "
                          "restarts the current match. If a map change is needed, the bot waits at "
                          "least 90 seconds and checks the loaded map first.",
                    inline=False,
                )
                applied = request.get("applied_objectives")
                if isinstance(applied, list) and len(applied) == 5:
                    embed.add_field(name="Server response (sectors 1?5)",
                                    value=" ? ".join(map(str, applied))[:1024], inline=False)
            embed.add_field(name="RCON name", value=f"`{request['rcon_name']}`", inline=False)
        if status in {"approved", "denied", "waiting_for_players"}:
            embed.add_field(
                name="Resolved by",
                value=f"<@{int(request['resolved_by'])}>",
                inline=True,
            )
        backend_message = str(request.get("backend_message") or "").strip()
        if backend_message:
            embed.add_field(name="Server response", value=backend_message[:1024], inline=False)
        backend_error = str(request.get("backend_error") or "").strip()
        if backend_error:
            embed.add_field(
                name="Last server error",
                value=f"`{backend_error[:1000]}`",
                inline=False,
            )
        image_url = str(request.get("image_url") or "").strip()
        if image_url.startswith("https://"):
            embed.set_thumbnail(url=image_url)
        return embed

    def _backend(self, server_name: str = PUBLIC_BACKEND_NAME):
        return get_hll_backend_client(server_name)

    @staticmethod
    def _map_cache_path(server_name: str) -> Path:
        if server_name == PUBLIC_BACKEND_NAME:
            return MAP_CACHE_PATH
        raise KeyError(f"Unknown map request server: {server_name}")

    async def _get_channel(
        self,
        channel_id: int,
    ) -> discord.TextChannel | discord.Thread | None:
        channel = self.bot.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                return None
        return channel if isinstance(channel, (discord.TextChannel, discord.Thread)) else None

    async def _ensure_panel(self) -> None:
        await self.bot.wait_until_ready()
        channel = await self._get_channel(REQUEST_CHANNEL_ID)
        if channel is None:
            LOGGER.error("Could not access event map request channel %s", REQUEST_CHANNEL_ID)
            return

        message: discord.Message | None = None
        message_id = self._panel_state.get("message_id")
        if isinstance(message_id, int):
            try:
                message = await channel.fetch_message(message_id)
            except discord.NotFound:
                message = None
            except (discord.Forbidden, discord.HTTPException):
                LOGGER.exception("Could not fetch the event map request panel")
                return
        try:
            if message is None:
                message = await channel.send(
                    embed=self.build_panel_embed(),
                    view=self._panel_view,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            else:
                await message.edit(
                    embed=self.build_panel_embed(),
                    view=self._panel_view,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
        except (discord.Forbidden, discord.HTTPException):
            LOGGER.exception("Could not publish the event map request panel")
            return

        self._panel_state = {"channel_id": channel.id, "message_id": message.id}
        atomic_json_dump(PANEL_STATE_PATH, self._panel_state, indent=2)

    async def _refresh_panel_embed(self) -> None:
        channel_id = int(self._panel_state.get("channel_id") or REQUEST_CHANNEL_ID)
        message_id = self._panel_state.get("message_id")
        if not isinstance(message_id, int):
            LOGGER.warning("Could not refresh event map panel because its message ID is missing")
            return
        channel = await self._get_channel(channel_id)
        if channel is None:
            LOGGER.warning("Could not refresh event map panel because channel %s is unavailable", channel_id)
            return
        try:
            message = await channel.fetch_message(message_id)
            await message.edit(
                embed=self.build_panel_embed(),
                view=self._panel_view,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            LOGGER.exception("Could not refresh event map request panel %s", message_id)

    async def _midpoint_options(self, map_data: dict[str, str]) -> list[str]:
        if map_data.get("server_name", PUBLIC_BACKEND_NAME) != PUBLIC_BACKEND_NAME:
            return []
        async with self._sector_lock:
            cached = _read_json(SECTOR_CACHE_PATH)
            try:
                age = time.time() - float(cached.get("fetched_at", 0))
            except (TypeError, ValueError):
                age = MAP_CACHE_MAX_AGE.total_seconds()
            maps = cached.get("maps")
            if not isinstance(maps, list) or age >= MAP_CACHE_MAX_AGE.total_seconds():
                maps = await self._backend(PUBLIC_BACKEND_NAME).get_all_sector_options()
                atomic_json_dump(SECTOR_CACHE_PATH, {"fetched_at": time.time(), "maps": maps})
        for entry in maps:
            if isinstance(entry, dict) and map_data["rcon_name"] in entry.get("variants", []):
                return self._sector_three_names(entry)
        return []

    @staticmethod
    def _sector_three_names(options: dict[str, Any]) -> list[str]:
        for sector in options.get("sectors", []):
            if sector.get("sector") == "Sector_3":
                return list(dict.fromkeys(
                    str(objective["name"]) for objective in sector.get("objectives", [])
                    if objective.get("name")
                ))
        return []

    @staticmethod
    def _match_midpoint(requested, choices):
        def normalize(name):
            text = unicodedata.normalize("NFKD", name.casefold())
            return "".join(char for char in text if char.isalnum())

        if requested in choices:
            return requested
        key = normalize(requested)
        matches = [choice for choice in choices if key and normalize(choice) == key]
        return matches[0] if len(matches) == 1 else None

    def waiting_map_target(self) -> str | None:
        for request in self._requests.values():
            if (isinstance(request, dict) and request.get("server_name") == PUBLIC_BACKEND_NAME
                    and request.get("status") == "waiting_for_players"):
                return request.get("rcon_name")
        return None

    async def _apply_map_request(self, request: dict[str, Any]) -> dict[str, Any]:
        server_name = str(request.get("server_name") or PUBLIC_BACKEND_NAME)
        if server_name not in MAP_SERVER_OPTIONS:
            raise HLLBackendError(f"Unknown map request server: {server_name}")
        lock = self._server_map_locks.setdefault(server_name, asyncio.Lock())
        async with lock:
            if any(
                other is not request
                and isinstance(other, dict)
                and other.get("status") == "waiting_for_players"
                and other.get("server_name") == server_name
                for other in self._requests.values()
            ):
                raise HLLBackendError("Another midpoint request is waiting for players on this server")
            backend = self._backend(server_name)
            target = str(request["rcon_name"])
            midpoint = str(request.get("midpoint") or "")
            if midpoint and not self._match_midpoint(midpoint, await self._midpoint_options(request)):
                raise HLLBackendError("The selected midpoint is not available for this map variant")

            voting = self.bot.get_cog("[API] MapVote")
            priority = voting.approved_map_request(target) if voting else nullcontext()
            async with priority:
                if not midpoint:
                    if voting:
                        voting.expect_map_load()
                    return await backend.change_map(target)
                return await self._apply_midpoint(request, backend, target, midpoint, voting)

    async def _apply_midpoint(self, request, backend, target, midpoint, voting):
        if not await self._server_has_players(backend, request):
            return self._defer_midpoint()
        # This live read returns the exact variant, unlike friendly game-state names.
        current = await backend.get_sector_options()
        request["running_map"] = current["mapRconName"]
        request.pop("map_queued_empty", None)
        waiting_for_load = bool(request.get("layout_not_before"))
        needs_change = current["mapRconName"] != target and not waiting_for_load
        if needs_change:
            await backend.change_map(target)
            request["layout_not_before"] = time.time() + MAP_FLIP_DELAY_SECONDS
            atomic_json_dump(REQUEST_STATE_PATH, self._requests, indent=2, ensure_ascii=False)
            # Always re-read after the map-change wait, even if persistence
            # took long enough that the deadline has already passed.
            remaining = max(0, float(request["layout_not_before"]) - time.time())
            await asyncio.sleep(remaining)
            current = await backend.get_sector_options()
        else:
            remaining = float(request.get("layout_not_before") or 0) - time.time()
            if remaining > 0:
                await asyncio.sleep(remaining)
                current = await backend.get_sector_options()
        # Players can leave while the map is loading. Never send a layout
        # mutation to an empty server, even after a successful map flip.
        if not await self._server_has_players(backend, request):
            return self._defer_midpoint()
        # The backend can still report the previous map after 90 seconds.
        # Keep checking automatically without issuing another map flip.
        for _ in range(MAP_LOAD_RECHECKS):
            if current["mapRconName"] == target:
                break
            await asyncio.sleep(MAP_LOAD_CHECK_INTERVAL_SECONDS)
            if not await self._server_has_players(backend, request):
                return self._defer_midpoint()
            current = await backend.get_sector_options()
        request["running_map"] = current["mapRconName"]
        if current["mapRconName"] != target:
            request.pop("layout_not_before", None)
            raise HLLBackendError(
                "The requested map is not running yet after automatic load checks. "
                "The layout was not applied; retry approval when it has loaded."
            )
        # CRCON can briefly return objectives for the previous variant after a flip.
        for attempt in range(3):
            if current["mapRconName"] != target:
                raise HLLBackendError("Map changed while checking Sector 3")
            choices = self._sector_three_names(current)
            match = self._match_midpoint(midpoint, choices)
            if match and len(current.get("sectors", [])) == 5:
                midpoint = match
                break
            if attempt == 2:
                raise HLLBackendError(
                    f"Sector 3 {midpoint!r} unavailable on running map variant {target}. "
                    f"Live choices: {', '.join(choices) or 'none'}"
                )
            await asyncio.sleep(3)
            if not await self._server_has_players(backend, request):
                return self._defer_midpoint()
            current = await backend.get_sector_options()
        if voting:
            voting.expect_map_load(restart=True)
        result = await backend.set_sector_layout(target, ["RANDOM", "RANDOM", midpoint, "RANDOM", "RANDOM"])
        request["applied_objectives"] = result.get("appliedObjectives", [])
        return result

    @staticmethod
    def _player_count(state) -> int:
        try:
            counts = [int(state[key]) for key in ("num_allied_players", "num_axis_players")]
        except (KeyError, TypeError, ValueError):
            raise HLLBackendError("Could not determine whether the server has players")
        if any(count < 0 for count in counts):
            raise HLLBackendError("Invalid server player count")
        return sum(counts)

    @classmethod
    async def _population(cls, backend):
        state = {}
        try:
            state = await backend.get_mapvote_game_state()
            count = cls._player_count(state)
            if count:
                return count, state
        except HLLBackendError:
            LOGGER.warning("CRCON team counts unavailable, checking connected players")
        try:
            return await backend.get_connected_player_count(), state
        except HLLBackendError:
            LOGGER.warning("CRCON player roster unavailable, deferring midpoint")
            return None, state

    @classmethod
    async def _server_has_players(cls, backend, request=None) -> bool:
        count, _ = await cls._population(backend)
        if request is not None:
            request["player_count"] = count
            request["server_checked_at"] = int(time.time())
        return count is not None and count > 0

    async def _server_snapshot(self, server_name: str) -> dict[str, Any]:
        backend = self._backend(server_name)
        count, state = await self._population(backend)
        snapshot = {"running_map": "Unknown", "player_count": count, "server_checked_at": int(time.time())}
        current = (state or {}).get("current_map")
        if isinstance(current, dict) and current.get("id"):
            snapshot["running_map"] = current["id"]
        if server_name == PUBLIC_BACKEND_NAME:
            try:
                snapshot["running_map"] = (await backend.get_sector_options())["mapRconName"]
            except HLLBackendError:
                LOGGER.warning("Could not read request server map for %s", server_name, exc_info=True)
        return snapshot

    @staticmethod
    def _defer_midpoint() -> dict[str, Any]:
        return {"deferred": True, "message": "Queued. The bot checks every 30 seconds and applies Sector 3 once it confirms a player is online and the map is ready."}

    async def _notify_map_requester(self, request, message: str) -> None:
        channel = await self._get_channel(int(request.get("request_channel_id") or REQUEST_CHANNEL_ID))
        if channel is not None:
            try:
                await channel.send(
                    f"<@{int(request['requester_id'])}> {message}",
                    allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
                )
            except discord.HTTPException:
                LOGGER.exception("Could not notify map requester")

    async def _resume_deferred_map(self, request: dict[str, Any]) -> None:
        try:
            result = await self._apply_map_request(request)
        except Exception as exc:
            LOGGER.exception("Deferred midpoint request failed")
            request["status"] = "pending"
            request["backend_error"] = str(exc) or type(exc).__name__
            request["backend_error_at"] = datetime.now(timezone.utc).isoformat()
            notice = "Your queued map/midpoint request could not be completed. Staff can retry its approval."
        else:
            if result.get("deferred"):
                return
            request["status"] = "approved"
            request["resolved_at"] = datetime.now(timezone.utc).isoformat()
            request["backend_message"] = str(result.get("message") or "Selected midpoint applied.")
            notice = f"Your requested map **{request['friendly_name']}** and midpoint **{request['midpoint']}** have now been applied."
        atomic_json_dump(REQUEST_STATE_PATH, self._requests, indent=2, ensure_ascii=False)
        channel = await self._get_channel(int(request["approval_channel_id"]))
        if channel is not None:
            try:
                fields = {
                    "embed": self._request_embed(request),
                    "view": self._approval_view if request["status"] == "pending" else None,
                    "allowed_mentions": discord.AllowedMentions.none(),
                }
                old_key = str(request["approval_message_id"])
                try:
                    message = await channel.fetch_message(int(old_key))
                    await message.edit(**fields)
                except discord.NotFound as exc:
                    if exc.code != 10008:
                        raise
                    message = await channel.send(**fields)
                    async with self._request_lock:
                        self._requests.pop(old_key, None)
                        request["approval_message_id"] = message.id
                        self._requests[str(message.id)] = request
                        atomic_json_dump(REQUEST_STATE_PATH, self._requests, indent=2, ensure_ascii=False)
            except discord.HTTPException:
                LOGGER.exception("Could not update deferred map approval")
        await self._notify_map_requester(request, notice)
        await self._refresh_panel_embed()

    async def _watch_deferred_maps(self) -> None:
        await self.bot.wait_until_ready()
        while True:
            for request in list(self._requests.values()):
                if not isinstance(request, dict) or request.get("status") != "waiting_for_players":
                    continue
                try:
                    # Read failures leave the approved request queued for the next poll.
                    if await self._server_has_players(self._backend(str(request["server_name"]))):
                        await self._resume_deferred_map(request)
                except Exception:
                    LOGGER.exception("Could not check deferred midpoint request")
            await asyncio.sleep(PLAYER_CHECK_INTERVAL_SECONDS)

    async def _map_catalogue(self, server_name: str) -> list[dict[str, str]]:
        async with self._map_lock:
            cache_path = self._map_cache_path(server_name)
            cached = _read_json(cache_path)
            cached_maps = cached.get("maps")
            fetched_at_raw = str(cached.get("fetched_at") or "")
            fresh = False
            try:
                fetched_at = datetime.fromisoformat(fetched_at_raw)
                if fetched_at.tzinfo is None:
                    fetched_at = fetched_at.replace(tzinfo=timezone.utc)
                fresh = datetime.now(timezone.utc) - fetched_at < MAP_CACHE_MAX_AGE
            except ValueError:
                pass

            if fresh and isinstance(cached_maps, list):
                return [item for item in cached_maps if isinstance(item, dict)]

            try:
                raw_maps = await self._backend(server_name).get_available_maps()
            except HLLBackendError:
                if isinstance(cached_maps, list) and cached_maps:
                    LOGGER.warning(
                        "Using stale server map catalogue for %s",
                        server_name,
                        exc_info=True,
                    )
                    return [item for item in cached_maps if isinstance(item, dict)]
                raise

            maps = []
            for raw_map in raw_maps:
                cleaned = _clean_map(raw_map)
                if cleaned is not None:
                    maps.append(cleaned)
            maps.sort(
                key=lambda item: (
                    item["friendly_name"].casefold(),
                    item["game_mode"].casefold(),
                    item["time_of_day"].casefold(),
                    item["rcon_name"].casefold(),
                )
            )
            if not maps:
                raise HLLBackendError(
                    f"The server returned no valid maps for {MAP_SERVER_OPTIONS[server_name]}"
                )
            atomic_json_dump(
                cache_path,
                {
                    "fetched_at": datetime.now(timezone.utc).isoformat(),
                    "maps": maps,
                },
                indent=2,
                ensure_ascii=False,
            )
            return maps

    async def open_map_picker(
        self,
        interaction: discord.Interaction,
        *,
        server_name: str,
        server_label: str,
    ) -> None:
        if MAP_SERVER_OPTIONS.get(server_name) != server_label:
            await interaction.followup.send(
                "That map server selection is invalid. Please start the request again.",
                ephemeral=True,
            )
            return
        try:
            maps = await self._map_catalogue(server_name)
        except (HLLBackendError, KeyError) as exc:
            LOGGER.warning("Could not open %s map catalogue: %s", server_name, exc)
            await interaction.followup.send(
                f"The {server_label} server map catalogue is unavailable. Please contact staff.",
                ephemeral=True,
            )
            return

        maps_by_name: dict[str, list[dict[str, str]]] = {}
        for map_data in maps:
            request_map = {
                **map_data,
                "server_name": server_name,
                "server_label": server_label,
            }
            maps_by_name.setdefault(map_data["friendly_name"], []).append(request_map)
        await interaction.followup.send(
            f"**{server_label} server**\n{BaseMapView.prompt(maps_by_name, page=0)}",
            view=BaseMapView(self, maps_by_name, page=0),
            ephemeral=True,
        )

    async def create_request(
        self,
        interaction: discord.Interaction,
        map_data: dict[str, str],
    ) -> None:
        server_name = str(map_data.get("server_name") or "")
        server_label = str(map_data.get("server_label") or "")
        if MAP_SERVER_OPTIONS.get(server_name) != server_label:
            await interaction.followup.send(
                "That map server selection is invalid. Please start the request again.",
                ephemeral=True,
            )
            return
        midpoint = str(map_data.get("midpoint") or "")
        if midpoint:
            try:
                valid = midpoint in await self._midpoint_options(map_data)
            except HLLBackendError:
                valid = False
            if not valid:
                await interaction.followup.send("Choose a valid midpoint for the selected map.", ephemeral=True)
                return
        snapshot = await self._server_snapshot(server_name)
        approval_channel = await self._get_channel(APPROVAL_CHANNEL_ID)
        if approval_channel is None:
            await interaction.followup.send(
                "The staff approval channel is unavailable.",
                ephemeral=True,
            )
            return

        async with self._request_lock:
            for key, existing in list(self._requests.items()):
                if not isinstance(existing, dict) or (
                    existing.get("status") not in {"pending", "processing", "waiting_for_players"}
                    or int(existing.get("requester_id") or 0) != interaction.user.id
                    or existing.get("request_type", "map") != "map"
                    or existing.get("server_name", PUBLIC_BACKEND_NAME) != server_name
                ):
                    continue
                # Older versions left a pending record behind when staff deleted
                # the approval post. Only a confirmed missing message frees it.
                if (existing["status"] == "pending"
                        and existing.get("approval_channel_id") == approval_channel.id
                        and existing.get("approval_message_id")):
                    try:
                        await approval_channel.fetch_message(int(existing["approval_message_id"]))
                    except discord.NotFound as exc:
                        if exc.code == 10008:
                            existing["status"] = "cancelled"
                            existing["resolved_at"] = datetime.now(timezone.utc).isoformat()
                            continue
                    except discord.HTTPException:
                        LOGGER.warning("Could not verify approval message %s", key)
                await interaction.followup.send(
                    f"You already have a pending map request for **{server_label}**.",
                    ephemeral=True,
                )
                return

            request: dict[str, Any] = {
                **map_data,
                **snapshot,
                "request_type": "map",
                "requester_id": interaction.user.id,
                "request_channel_id": interaction.channel_id,
                "status": "pending",
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            try:
                approval_message = await approval_channel.send(
                    embed=self._request_embed(request),
                    view=self._approval_view,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except (discord.Forbidden, discord.HTTPException):
                LOGGER.exception("Could not create event map approval request")
                await interaction.followup.send(
                    "Discord could not send your request to staff.",
                    ephemeral=True,
                )
                return

            request["approval_channel_id"] = approval_channel.id
            request["approval_message_id"] = approval_message.id
            self._requests[str(approval_message.id)] = request
            atomic_json_dump(REQUEST_STATE_PATH, self._requests, indent=2, ensure_ascii=False)

        await interaction.followup.send(
            f"Your **{server_label}** request for "
            f"**{map_data['friendly_name']} — {_variant_label(map_data)}** "
            "has been sent to staff.",
            ephemeral=True,
        )

    async def create_admin_cam_request(
        self,
        interaction: discord.Interaction,
        *,
        duration_hours: int,
        server_name: str,
        server_label: str,
    ) -> None:
        guild = interaction.guild
        member = interaction.user
        if guild is None or not isinstance(member, discord.Member):
            await interaction.followup.send(
                "Admin cam access can only be requested from inside the server.",
                ephemeral=True,
            )
            return
        if ADMIN_CAM_SERVER_OPTIONS.get(server_name) != server_label:
            await interaction.followup.send(
                "That admin cam server selection is invalid. Please start the request again.",
                ephemeral=True,
            )
            return

        approval_channel = await self._get_channel(APPROVAL_CHANNEL_ID)
        if approval_channel is None:
            await interaction.followup.send(
                "The staff approval channel is unavailable.",
                ephemeral=True,
            )
            return

        admin_cog = self.bot.get_cog("[API] T17ServerAdmin")
        resolve_identity = getattr(admin_cog, "resolve_admin_cam_identity", None)
        if not callable(resolve_identity):
            await interaction.followup.send(
                "The temporary admin cam service is unavailable.",
                ephemeral=True,
            )
            return

        try:
            player_id, source, queries, identity_label = await resolve_identity(
                member,
                server_name,
            )
        except Exception as exc:
            LOGGER.exception(
                "Could not resolve admin cam identity server=%s member_id=%s: %s",
                server_name,
                member.id,
                exc,
            )
            await interaction.followup.send(
                "The player identity lookup is temporarily unavailable. Please try again later.",
                ephemeral=True,
            )
            return
        if not player_id:
            message = (
                "I could not resolve your T17 ID. Use **Show My T17 ID** to check your stored "
                "record, or contact an admin to correct it."
            )
            await interaction.followup.send(message, ephemeral=True)
            return

        description = (
            queries[0]
            if queries
            else self._t17_lookup.normalize_discord_username(
                member.display_name,
                strip_rank_prefix=True,
            )
            or member.display_name
        )

        async with self._request_lock:
            if any(
                str(request.get("status")) in {"pending", "processing"}
                and int(request.get("requester_id") or 0) == member.id
                and str(request.get("request_type") or "map") == "admin_cam"
                and str(request.get("server_name") or PUBLIC_BACKEND_NAME) == server_name
                for request in self._requests.values()
                if isinstance(request, dict)
            ):
                await interaction.followup.send(
                    f"You already have a pending admin cam request for **{server_label}**.",
                    ephemeral=True,
                )
                return

            request: dict[str, Any] = {
                "request_type": "admin_cam",
                "guild_id": guild.id,
                "requester_id": member.id,
                "requester_display_name": member.display_name,
                "request_channel_id": interaction.channel_id,
                "status": "pending",
                "created_at": datetime.now(timezone.utc).isoformat(),
                "player_id": player_id,
                "identity_label": identity_label,
                "description": description,
                "source": source,
                "queries": queries,
                "duration_hours": int(duration_hours),
                "server_name": server_name,
                "server_label": server_label,
            }
            try:
                approval_message = await approval_channel.send(
                    embed=self._request_embed(request),
                    view=self._approval_view,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except (discord.Forbidden, discord.HTTPException):
                LOGGER.exception("Could not create admin cam approval request")
                await interaction.followup.send(
                    "Discord could not send your admin cam request to staff.",
                    ephemeral=True,
                )
                return

            request["approval_channel_id"] = approval_channel.id
            request["approval_message_id"] = approval_message.id
            self._requests[str(approval_message.id)] = request
            atomic_json_dump(REQUEST_STATE_PATH, self._requests, indent=2, ensure_ascii=False)

        await interaction.followup.send(
            f"Your **{server_label}** admin cam request for **{duration_hours} hour(s)** "
            "has been sent to staff.",
            ephemeral=True,
        )

    async def _grant_admin_cam_request(
        self,
        request: dict[str, Any],
        approver: discord.abc.User,
    ) -> dict[str, Any]:
        admin_cog = self.bot.get_cog("[API] T17ServerAdmin")
        grant_method = getattr(admin_cog, "grant_temporary_admin_cam", None)
        if not callable(grant_method):
            raise HLLBackendError("The temporary admin cam service is unavailable")

        grant = await grant_method(
            guild_id=int(request["guild_id"]),
            user_id=int(request["requester_id"]),
            member_display_name=str(request.get("requester_display_name") or request["requester_id"]),
            player_id=str(request["player_id"]),
            description=str(request.get("description") or request["player_id"]),
            server_name=str(request.get("server_name") or PUBLIC_BACKEND_NAME),
            server_label=str(request.get("server_label") or "Public"),
            source=str(request.get("source") or "stored_mapping"),
            queries=[
                str(query)
                for query in request.get("queries", [])
                if str(query).strip()
            ],
            duration_hours=int(request["duration_hours"]),
            granted_by_id=int(approver.id),
            granted_by_name=str(getattr(approver, "display_name", approver)),
        )
        if not isinstance(grant, dict):
            raise HLLBackendError("The temporary admin cam service returned an invalid result")
        return grant

    async def resolve_request(
        self,
        interaction: discord.Interaction,
        *,
        approved: bool,
    ) -> None:
        if not self._can_approve(interaction.user):
            await interaction.response.send_message(
                "You do not have permission to resolve requests.",
                ephemeral=True,
            )
            return
        if interaction.message is None:
            await interaction.response.send_message(
                "I could not identify this request.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=approved)
        message_key = str(interaction.message.id)
        async with self._request_lock:
            request = self._requests.get(message_key)
            if not isinstance(request, dict):
                await interaction.followup.send("This request is no longer active.", ephemeral=True)
                return
            if str(request.get("status")) != "pending":
                await interaction.followup.send(
                    f"This request is already **{request.get('status')}**.",
                    ephemeral=True,
                )
                return
            if approved and str(request.get("request_type") or "map") == "map" and any(
                other is not request
                and isinstance(other, dict)
                and other.get("status") == "waiting_for_players"
                and other.get("server_name") == request.get("server_name")
                for other in self._requests.values()
            ):
                await interaction.followup.send(
                    "This server already has an approved midpoint request waiting for a player to join. Please let it finish first.",
                    ephemeral=True,
                )
                return
            request["status"] = "processing" if approved else "denied"
            request.pop("backend_error", None)
            request.pop("backend_error_at", None)
            if not approved:
                request["resolved_by"] = interaction.user.id
                request["resolved_at"] = datetime.now(timezone.utc).isoformat()
            atomic_json_dump(REQUEST_STATE_PATH, self._requests, indent=2, ensure_ascii=False)

        if approved:
            request_type = str(request.get("request_type") or "map")
            try:
                if request_type == "admin_cam":
                    result = await self._grant_admin_cam_request(request, interaction.user)
                else:
                    result = await self._apply_map_request(request)
            except Exception as exc:
                error_message = str(exc) or type(exc).__name__
                async with self._request_lock:
                    current = self._requests.get(message_key)
                    if isinstance(current, dict) and current.get("status") == "processing":
                        current["status"] = "pending"
                        current["backend_error"] = error_message
                        current["backend_error_at"] = datetime.now(timezone.utc).isoformat()
                        atomic_json_dump(
                            REQUEST_STATE_PATH,
                            self._requests,
                            indent=2,
                            ensure_ascii=False,
                        )
                LOGGER.exception(
                    "Server request approval failed request_id=%s request_type=%s target=%s: %s",
                    message_key,
                    request_type,
                    request.get("rcon_name") or request.get("player_id"),
                    error_message,
                )
                try:
                    await interaction.message.edit(
                        embed=self._request_embed(request),
                        view=self._approval_view,
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                except discord.HTTPException:
                    LOGGER.exception(
                        "Could not display backend failure on event request %s",
                        message_key,
                    )
                failure_label = (
                    "The server did not grant admin cam access"
                    if request_type == "admin_cam"
                    else "The server could not complete the map/layout request (the map may already have changed)"
                )
                await interaction.followup.send(
                    f"{failure_label}: `{error_message[:1500]}`",
                    ephemeral=True,
                )
                return

            async with self._request_lock:
                request["status"] = "waiting_for_players" if result.get("deferred") else "approved"
                request["resolved_by"] = interaction.user.id
                request["resolved_at"] = datetime.now(timezone.utc).isoformat()
                if request_type == "admin_cam":
                    request["expires_at"] = float(result["expires_at"])
                    request["backend_message"] = "Temporary Spectator admin cam access granted."
                else:
                    request["backend_message"] = str(result.get("message") or "Map change initiated.")
                atomic_json_dump(
                    REQUEST_STATE_PATH,
                    self._requests,
                    indent=2,
                    ensure_ascii=False,
                )

        try:
            await interaction.message.edit(
                embed=self._request_embed(request),
                view=None,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException:
            LOGGER.exception("Could not update resolved event request %s", message_key)

        await self._refresh_panel_embed()
        if request.get("status") == "waiting_for_players":
            await self._notify_map_requester(request, str(request["backend_message"]))
        if not approved:
            action = "denied"
        elif str(request.get("request_type") or "map") == "admin_cam":
            action = "approved and temporary admin cam access was granted"
        elif request.get("status") == "waiting_for_players":
            action = "approved and waiting for a player to join before applying the midpoint"
        elif request.get("midpoint"):
            action = "approved and the selected midpoint was applied"
        else:
            action = "approved and the map change was initiated"
        await interaction.followup.send(f"Request {action}.", ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(EventMapRequests(bot))
