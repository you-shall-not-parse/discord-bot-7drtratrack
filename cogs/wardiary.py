import asyncio
import csv
import io
import ipaddress
import json
import logging
import os
import re
import socket
from contextlib import ExitStack, closing
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Awaitable, Callable, Optional
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse
from zoneinfo import ZoneInfo

import discord
from discord import app_commands
from discord.ext import commands, tasks
from state_io import atomic_json_dump

from config.common import CLAN_NAMES_PATH, MAIN_GUILD_ID, SCOREBOARD_FONT_PATH
from config.hll_API_config import bifrost_stats_host, retired_stats_host
from data_paths import data_path
from diary_board import caption, month_label, month_options, parse_month, render_poster, render_ratings_poster
import hll_ratings


log = logging.getLogger(__name__)


# -----------------------------
# Config (fill these in)
# -----------------------------

# Only members with one of these roles can use the submission button.
ALLOWED_ROLE_IDS: list[int] = [1213495462632361994, 1097946543065137183, 1097946662942560407]

# Target Discord forum channel where war diary posts should live.
WAR_DIARY_FORUM_CHANNEL_ID: int = 1489703502426018002
DIARYBOARD_CHANNEL_ID = 1097984095411253279
DIARYBOARD_TIME = time(9, tzinfo=ZoneInfo("Europe/London"))

# Companion channel where each submitted result gets a discussion thread.
EVENT_REVIEW_CHANNEL_ID: int = 1116768642017796146
EVENT_REVIEW_AUTO_ARCHIVE_MINUTES: int = 10080
TRANSCRIPT_SIZE_MARGIN: int = 1024

# The persistent submission post created inside the forum.
SUBMISSION_POST_NAME: str = "Result Submission"
SUBMISSION_POST_AUTO_ARCHIVE_MINUTES: int = 10080

# 7DR is always the home clan for submissions.
HOME_CLAN_NAME: str = "7DR"

# GIF shown on the persistent submission embed.
SUBMISSION_EMBED_GIF_URL: str = "https://cdn.discordapp.com/attachments/1098976074852999261/1449844246348824757/file_00000000f2886246a918d715405f88e4-1.png?ex=69d0bc6d&is=69cf6aed&hm=0ed873d346e5eb80dc9f28907c70fe800842bb78d738efe3f0e09764712e9910"

# Clan names are loaded from this file.
CLAN_CONFIG_PATH: str = CLAN_NAMES_PATH

# Persistent state for the submission post.
STATE_PATH: str = data_path("wardiary_state.json")
STATS_STATE_PATH: str = data_path("wardiary_stats_state.json")
MAP_IMAGES_DIR: str = data_path("map_images")

# Optional font/background assets for the generated result image.
FONT_PATH: str = SCOREBOARD_FONT_PATH
RESULT_BACKGROUND_PATH: str = os.path.join(os.path.dirname(__file__), "scoreboard_gif.gif")
BACKGROUND_GIF_PATH: str = os.path.join(os.path.dirname(__file__), "scoreboard_gif.gif")
BACKGROUND_IMAGE_PATH: str = os.path.join(os.path.dirname(__file__), "scoreboard_blank.jpg")
GIF_WIN_INTERVAL: int = 5
OTHER_MAP_OPTION: str = "Other"
MATCH_TYPE_OPTIONS: list[str] = ["Competitive", "Friendly"]
PLAYED_AS_OPTIONS: tuple[str, ...] = ("Axis", "Allies", "British", "Canadians")
OTHER_MIDPOINT_OPTION: str = "Other / not listed"
MAX_CRCON_RESPONSE_BYTES: int = 5 * 1024 * 1024
CRCON_USER_AGENT: str = (
	"Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
	"(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
)
LEGACY_STATS_BASE_URLS: dict[str, str] = {
	"7drhistostats.hllfrontline.com": "https://7drstats.hllfrontline.com",
	"7dr-stats.hlladmin.com": "https://7drstats.hllfrontline.com",
}

WAR_DIARY_MAP_IMAGE_FILES: dict[str, str] = {
	"Elsenborn Ridge": "Elsenborn Ridge.png",
	"Carentan": "Carentan.png",
	"Foy": "Foy.png",
	"Hill 400": "Hill 400.png",
	"St. Marie Du Mont": "St. Marie Du Mont.png",
	"Juno Beach": "Juno Beach.png",
	"Utah Beach": "Utah Beach.png",
	"St. Mere Eglise": "St. Mere Eglise.png",
	"El Alamein": "El Alamein.png",
	"Mortain": "Mortain.png",
	"Smolensk": "Smolensk.png",
	"Driel": "Driel.png",
	"Kursk": "Kursk.png",
	"Hurtgen Forest": "Hurtgen Forest.png",
	"Remagen": "Remagen.png",
	"Omaha Beach": "Omaha Beach.png",
	"Kharkov": "Kharkov.png",
	"Purple Heart Lane": "Purple Heart Lane.png",
	"Tobruk": "Tobruk.png",
	"Stalingrad": "Stalingrad.png",
}

WAR_DIARY_MAP_OPTIONS: list[str] = [
	"Elsenborn Ridge",
	"Carentan",
	"Foy",
	"Hill 400",
	"St. Marie Du Mont",
	"Juno Beach",
	"Utah Beach",
	"St. Mere Eglise",
	"El Alamein",
	"Mortain",
	"Smolensk",
	"Driel",
	"Kursk",
	"Hurtgen Forest",
	"Remagen",
	"Omaha Beach",
	"Kharkov",
	"Purple Heart Lane",
	"Tobruk",
	"Stalingrad",
	OTHER_MAP_OPTION,
]

# Current neutral-sector strongpoint labels from the HLL map catalogue:
# https://github.com/l1tku/hll-default-garrisons/blob/main/js/maps.js
WAR_DIARY_MIDPOINTS: dict[str, tuple[str, str, str]] = {
	"Elsenborn Ridge": ("ROAD TO ELSENBORN RIDGE", "DUGOUT TANKS", "CHECKPOINT"),
	"Carentan": ("TRAIN STATION", "TOWN CENTER", "CANAL CROSSING"),
	"Foy": ("WEST BEND", "SOUTHERN EDGE", "DUGOUT BARN"),
	"Hill 400": ("FLAK PITS", "HILL 400", "SOUTHERN APPROACH"),
	"St. Marie Du Mont": ("THE DUGOUT", "AA NETWORK", "PIERRE'S FARM"),
	"Juno Beach": ("GRAYE-SUR-MER", "LA SEULLES RIVER", "MARKET SQUARE"),
	"Utah Beach": ("WN7", "THE CHAPEL", "WN4"),
	"St. Mere Eglise": ("HOSPICE", "SAINTE-MÈRE-ÉGLISE", "CHECKPOINT"),
	"El Alamein": ("VALLEY", "OASIS", "DESERT RAT TRENCHES"),
	"Mortain": ("SOUTHERN APPROACH", "LA PETITE CHAPELLE SAINT-MICHEL", "ABANDONED GERMAN CHECKPOINT"),
	"Smolensk": ("PYATNITSKII OVERPASS", "ZHELYABOVA SQUARE", "84TH BATTALION BRIDGE"),
	"Driel": ("BRICK FACTORY", "RAILWAY BRIDGE", "GARRISON EMPLACEMENTS"),
	"Kursk": ("THE WINDMILLS", "YAMKI", "OLEG'S HOUSE"),
	"Hurtgen Forest": ("THE SIEGFRIED LINE", "THE SCAR", "NORTH PASS"),
	"Remagen": ("ST. SEVERIN CHAPEL", "LUDENDORFF BRIDGE", "BAUERNHOF AM RHEIN"),
	"Omaha Beach": ("WEST VIERVILLE", "VIERVILLE SUR MER", "GARRISON BATTERY"),
	"Kharkov": ("WATER MILL", "ST MARY", "DISTILLERY"),
	"Purple Heart Lane": ("GROULT PILLBOX", "CARENTAN CAUSEWAY", "FLAK POSITION"),
	"Tobruk": ("DESERT RAT CAVES", "CHURCH GROUNDS", "ADMIRALTY HOUSE"),
	"Stalingrad": ("TRAIN STATION", "CARRIAGE DEPOT", "RAILWAY CROSSING"),
}


def _safe_int(value: Any) -> Optional[int]:
	try:
		return int(value)
	except Exception:
		return None


def _utcnow() -> datetime:
	return datetime.now(timezone.utc)


def _due_diary_month(now: datetime) -> date | None:
	"""The first automatic issue is December 2026, due on 1 January 2027."""
	local = now.astimezone(DIARYBOARD_TIME.tzinfo)
	if local.year < 2027 or (local.day == 1 and local.hour < DIARYBOARD_TIME.hour):
		return None
	return (local.date().replace(day=1) - timedelta(days=1)).replace(day=1)


def _score_options() -> list[tuple[int, int]]:
	return [(5, 0), (4, 1), (3, 2), (2, 3), (1, 4), (0, 5)]


def _parse_score(text: str) -> tuple[int, int]:
	cleaned = text.strip().replace(":", "-").replace(" ", "-")
	parts = [part for part in cleaned.split("-") if part]
	if len(parts) != 2:
		raise ValueError("Score must look like 3-2")

	left = _safe_int(parts[0])
	right = _safe_int(parts[1])
	if left is None or right is None:
		raise ValueError("Score must be two numbers")
	if left < 0 or right < 0:
		raise ValueError("Score must be non-negative")
	if left == right:
		raise ValueError("Score cannot be a draw")
	if left + right != 5:
		raise ValueError("Score must add up to 5 (for example 3-2, 4-1, 5-0)")
	return left, right


def _canonical_stats_link(text: str) -> Optional[str]:
	value = (text or "").strip()
	if not value:
		return None
	parsed = urlparse(value)
	if parsed.scheme not in ("http", "https") or not parsed.hostname:
		raise ValueError("Stats link must start with http:// or https://")

	hostname = parsed.hostname.casefold()
	if retired_stats_host(hostname) and not bifrost_stats_host(hostname):
		raise ValueError("Use the completed match link from the current CRCON scoreboard")
	legacy_base_url = LEGACY_STATS_BASE_URLS.get(hostname)
	if legacy_base_url:
		legacy_base = urlparse(legacy_base_url)
		parsed = parsed._replace(
			scheme=legacy_base.scheme,
			netloc=legacy_base.netloc,
			path=f"{legacy_base.path.rstrip('/')}/{parsed.path.lstrip('/')}",
		)

	return parsed.geturl()


def _normalize_stats_link(text: str) -> Optional[str]:
	return _canonical_stats_link(text)


def _display_stats_link(text: str) -> Optional[str]:
	"""Return a browser-safe stats link while retaining match URLs internally."""
	try:
		canonical = _canonical_stats_link(text)
	except ValueError:
		return (text or "").strip() or None
	if canonical is None:
		return None
	return canonical


def _normalize_match_date(text: str) -> str:
	value = (text or "").strip()
	if not value:
		raise ValueError("Match date is required")
	try:
		parsed = datetime.strptime(value, "%d/%m/%y")
	except ValueError:
		raise ValueError("Match date must be in DD/MM/YY format") from None
	return parsed.strftime("%d/%m/%y")


def _normalize_recorded_result(value: Any) -> Optional[str]:
	match = re.fullmatch(r"\s*(\d+)\s*[-:]\s*(\d+)\s*", str(value or ""))
	if not match:
		return None
	left = int(match.group(1))
	right = int(match.group(2))
	if left == right or left + right != 5:
		return None
	return f"{left}-{right}"


def _spreadsheet_result(value: Any) -> str:
	result = _normalize_recorded_result(value)
	# CSV has no cell types. A formula containing only our validated numeric
	# score forces Excel and Google Sheets to display it as text instead of
	# auto-converting values such as 4-1 into a calendar date.
	return f'="{result}"' if result else ""


def _truncate_thread_name(name: str) -> str:
	clean = " ".join(name.split())
	if len(clean) <= 100:
		return clean
	return clean[:97] + "..."


def _event_review_thread_name(opponent_clan_name: str, map_name: str, match_date: str) -> str:
	return _truncate_thread_name(
		f"Event Review {HOME_CLAN_NAME} Vs {opponent_clan_name} {map_name} {match_date}"
	)


def _transcript_message_block(message: discord.Message) -> str:
	author_name = getattr(message.author, "display_name", str(message.author))
	author_id = getattr(message.author, "id", "unknown")
	created_at = message.created_at.astimezone(timezone.utc)
	lines = [
		f"[{created_at.strftime('%Y-%m-%d %H:%M:%S UTC')}] "
		f"{author_name} (Discord ID: {author_id})",
		(message.content or "").replace("\r\n", "\n").replace("\r", "\n").strip()
		or "[No text content]",
	]
	for attachment in message.attachments:
		lines.append(f"[Attachment: {attachment.filename}] {attachment.url}")
	for sticker in message.stickers:
		lines.append(f"[Sticker: {sticker.name}] {sticker.url}")
	for embed in message.embeds:
		parts = [str(part) for part in (embed.title, embed.description, embed.url) if part]
		lines.append(f"[Embed] {' | '.join(parts)}" if parts else "[Embed]")
	lines.append(f"[Message link] {message.jump_url}")
	return "\n".join(lines)


def _transcript_filename(thread_name: str) -> str:
	slug = re.sub(r"[^A-Za-z0-9_-]+", "-", thread_name).strip("-")[:70] or "event-review"
	return f"{slug}-transcript.txt"

def _media_extension(path: str) -> str:
	return os.path.splitext(path)[1].lower()


@dataclass(frozen=True)
class ClanConfig:
	name: str


@dataclass(frozen=True)
class MatchThreadRecord:
	thread_id: int
	clan_name: str
	opponent_clan_name: str
	match_date: str
	map_name: str = OTHER_MAP_OPTION
	midpoint_name: Optional[str] = None
	stats_link: Optional[str] = None
	played_as: Optional[str] = None
	allies_clan: Optional[str] = None
	axis_clan: Optional[str] = None
	is_7dr_win: bool = False


def _can_submit_member(member: discord.Member) -> bool:
	if not ALLOWED_ROLE_IDS:
		return True
	member_role_ids = {role.id for role in member.roles}
	return any(role_id in member_role_ids for role_id in ALLOWED_ROLE_IDS)


def _can_edit_member(member: discord.Member) -> bool:
	return member.guild_permissions.administrator or member.guild_permissions.manage_guild or _can_submit_member(member)


def _corrected_record(record: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
	updated = {**record, **changes}
	updated["match_date"] = _normalize_match_date(str(updated.get("match_date") or ""))
	opponent = " ".join(str(updated.get("opponent_clan_name") or "").split())
	if not opponent or len(opponent) > 80 or opponent.casefold() == HOME_CLAN_NAME.casefold():
		raise ValueError("Choose an opposing clan name of 1–80 characters.")
	updated["opponent_clan_name"] = opponent
	result = _normalize_recorded_result(updated.get("result"))
	if result is None or tuple(map(int, result.split("-"))) not in _score_options():
		raise ValueError("Result must be a valid 7DR score, e.g. 3-2 or 0-5.")
	updated["result"] = result
	left, right = map(int, result.split("-"))
	updated["is_7dr_win"] = left > right
	if updated.get("map_name") not in WAR_DIARY_MAP_OPTIONS:
		raise ValueError("Choose a listed War Diary map, or Other.")
	if updated.get("match_type") not in MATCH_TYPE_OPTIONS:
		raise ValueError("Match type must be Competitive or Friendly.")
	if updated.get("played_as") not in PLAYED_AS_OPTIONS:
		raise ValueError("Played as must be Axis, Allies, British, or Canadians.")
	midpoint = " ".join(str(updated.get("midpoint_name") or "").split())
	if not midpoint or len(midpoint) > 100:
		raise ValueError("Provide a midpoint of 1–100 characters.")
	updated["midpoint_name"] = midpoint
	updated["stats_link"] = _normalize_stats_link(str(updated.get("stats_link") or ""))
	home = str(updated.get("clan_name") or HOME_CLAN_NAME)
	updated["allies_clan"] = opponent if updated["played_as"] == "Axis" else home
	updated["axis_clan"] = home if updated["played_as"] == "Axis" else opponent
	return updated


class OpponentSelect(discord.ui.Select):
	def __init__(self, clans: list[ClanConfig]):
		self.clans = clans
		super().__init__(
			placeholder="Select the opposing clan...",
			min_values=1,
			max_values=1,
			options=[discord.SelectOption(label="Loading opponents...", value="__pending__")],
			disabled=True,
		)

	def set_options(self, clan_name: Optional[str], selected_opponent: Optional[str]) -> None:
		self.disabled = False
		options: list[discord.SelectOption] = []
		selected_label: Optional[str] = None
		for clan in self.clans:
			if clan.name == HOME_CLAN_NAME:
				continue
			is_default = clan.name == selected_opponent
			if is_default:
				selected_label = clan.name
			options.append(discord.SelectOption(label=clan.name, value=clan.name, default=is_default))

		self.options = options[:25] or [discord.SelectOption(label="No opposing clans configured", value="__none__", default=True)]
		self.placeholder = selected_label or "Select the opposing clan..."
		self.disabled = not bool(options)

	async def callback(self, interaction: discord.Interaction):
		view = self.view
		if not isinstance(view, WarDiarySubmissionView):
			return
		if not view.is_owner(interaction.user.id):
			await interaction.response.send_message("This submission form is not yours.", ephemeral=True)
			return

		selected = str(self.values[0])
		view.opponent_clan_name = selected

		refreshed: list[discord.SelectOption] = []
		selected_label: Optional[str] = None
		for option in self.options:
			is_default = str(option.value) == selected
			if is_default:
				selected_label = option.label
			refreshed.append(
				discord.SelectOption(label=option.label, value=str(option.value), default=is_default)
			)
		self.options = refreshed
		self.placeholder = selected_label or "Select the opposing clan..."

		view.refresh_score_options()
		await interaction.response.edit_message(view=view)


class ScoreSelect(discord.ui.Select):
	def __init__(self):
		super().__init__(
			placeholder="Select the result...",
			min_values=1,
			max_values=1,
			options=[discord.SelectOption(label="Pick an opponent first", value="5-0", default=True)],
			disabled=True,
		)

	def set_matchup(
		self,
		opponent_clan_name: Optional[str],
		selected_score: Optional[str],
		selected_match_type: Optional[str],
	) -> None:
		if not opponent_clan_name:
			self.disabled = True
			self.placeholder = "Select the result..."
			self.options = [discord.SelectOption(label="Pick an opponent first", value="5-0", default=True)]
			return

		self.disabled = False
		options: list[discord.SelectOption] = []
		selected_label: Optional[str] = None
		for match_type in MATCH_TYPE_OPTIONS:
			for left, right in _score_options():
				score = f"{left}-{right}"
				value = f"{match_type}|{score}"
				label = f"{match_type}: {HOME_CLAN_NAME} {score} {opponent_clan_name}"[:100]
				is_default = selected_score == score and selected_match_type == match_type
				if is_default:
					selected_label = label
				options.append(discord.SelectOption(label=label, value=value, default=is_default))

		self.options = options
		self.placeholder = selected_label or "Select the result..."

	async def callback(self, interaction: discord.Interaction):
		view = self.view
		if not isinstance(view, WarDiarySubmissionView):
			return
		if not view.is_owner(interaction.user.id):
			await interaction.response.send_message("This submission form is not yours.", ephemeral=True)
			return

		view.selected_match_type, view.selected_score = str(self.values[0]).split("|", 1)
		self.set_matchup(view.opponent_clan_name, view.selected_score, view.selected_match_type)
		view.refresh_submit_state()
		await interaction.response.edit_message(view=view)


class MapSelect(discord.ui.Select):
	def __init__(self):
		super().__init__(
			placeholder="Select the played map...",
			min_values=1,
			max_values=1,
			options=[
				discord.SelectOption(label=map_name, value=map_name)
				for map_name in WAR_DIARY_MAP_OPTIONS
			],
		)

	def set_selected_map(self, selected_map_name: Optional[str]) -> None:
		selected_label: Optional[str] = None
		refreshed: list[discord.SelectOption] = []
		for option in self.options:
			is_default = str(option.value) == selected_map_name
			if is_default:
				selected_label = option.label
			refreshed.append(
				discord.SelectOption(label=option.label, value=str(option.value), default=is_default)
			)
		self.options = refreshed
		self.placeholder = selected_label or "Select the played map..."

	async def callback(self, interaction: discord.Interaction):
		view = self.view
		if not isinstance(view, WarDiarySubmissionView):
			return
		if not view.is_owner(interaction.user.id):
			await interaction.response.send_message("This submission form is not yours.", ephemeral=True)
			return

		view.selected_map_name = str(self.values[0])
		self.set_selected_map(view.selected_map_name)
		view.selected_midpoint_name = None
		view.midpoint_select.set_map(view.selected_map_name, view.selected_midpoint_name)
		view.refresh_submit_state()
		await interaction.response.edit_message(view=view)


class MidpointSelect(discord.ui.Select):
	def __init__(self):
		super().__init__(
			placeholder="Pick a map first...",
			min_values=1,
			max_values=1,
			options=[discord.SelectOption(label="Pick a map first", value=OTHER_MIDPOINT_OPTION)],
			disabled=True,
		)

	def set_map(self, map_name: Optional[str], selected_midpoint_name: Optional[str]) -> None:
		if not map_name:
			self.disabled = True
			self.placeholder = "Pick a map first..."
			self.options = [discord.SelectOption(label="Pick a map first", value=OTHER_MIDPOINT_OPTION)]
			return

		self.disabled = False
		selected_label: Optional[str] = None
		options: list[discord.SelectOption] = []
		for midpoint_name in (*WAR_DIARY_MIDPOINTS.get(map_name, ()), OTHER_MIDPOINT_OPTION):
			is_default = midpoint_name == selected_midpoint_name
			if is_default:
				selected_label = midpoint_name
			options.append(discord.SelectOption(label=midpoint_name, value=midpoint_name, default=is_default))
		self.options = options
		self.placeholder = selected_label or "Select the midpoint..."

	async def callback(self, interaction: discord.Interaction):
		view = self.view
		if not isinstance(view, WarDiarySubmissionView):
			return
		if not view.is_owner(interaction.user.id):
			await interaction.response.send_message("This submission form is not yours.", ephemeral=True)
			return

		view.selected_midpoint_name = str(self.values[0])
		self.set_map(view.selected_map_name, view.selected_midpoint_name)
		view.refresh_submit_state()
		await interaction.response.edit_message(view=view)


class PlayedAsSelect(discord.ui.Select):
	def __init__(self):
		super().__init__(
			placeholder="Complete the match details first...",
			min_values=1,
			max_values=1,
			options=[discord.SelectOption(label=label, value=label) for label in PLAYED_AS_OPTIONS],
			disabled=True,
		)

	def set_enabled(self, enabled: bool, selected_played_as: Optional[str]) -> None:
		self.disabled = not enabled
		self.placeholder = selected_played_as or ("Select played as & continue..." if enabled else "Complete the match details first...")
		self.options = [
			discord.SelectOption(label=label, value=label, default=label == selected_played_as)
			for label in PLAYED_AS_OPTIONS
		]

	async def callback(self, interaction: discord.Interaction) -> None:
		view = self.view
		if not isinstance(view, WarDiarySubmissionView):
			return
		if not view.is_owner(interaction.user.id):
			await interaction.response.send_message("This submission form is not yours.", ephemeral=True)
			return

		view.selected_played_as = str(self.values[0])
		self.set_enabled(True, view.selected_played_as)
		await interaction.response.send_modal(view._build_modal())


class StatsLinkModal(discord.ui.Modal, title="Match Details"):
	match_date = discord.ui.TextInput(
		label="Match date (DD/MM/YY)",
		placeholder="03/04/26",
		required=True,
		max_length=8,
	)

	stats_link = discord.ui.TextInput(
		label="Stats link",
		placeholder="https://...",
		required=False,
		max_length=500,
	)

	other_midpoint = discord.ui.TextInput(
		label="Other midpoint (if not listed)",
		placeholder="Leave blank when a listed midpoint was selected",
		required=False,
		max_length=100,
	)

	def __init__(self, cog: "WarDiaryCog", clan_name: str, opponent_clan_name: str, selected_score: str):
		super().__init__()
		self.cog = cog
		self.clan_name = clan_name
		self.opponent_clan_name = opponent_clan_name
		self.selected_score = selected_score
		self.selected_map_name: str = OTHER_MAP_OPTION
		self.selected_midpoint_name: str = OTHER_MIDPOINT_OPTION
		self.selected_match_type: str = "Competitive"
		self.selected_played_as: str = "Allies"

	async def on_submit(self, interaction: discord.Interaction) -> None:
		if not interaction.guild or not isinstance(interaction.user, discord.Member):
			await interaction.response.send_message("Use this in a server.", ephemeral=True)
			return

		try:
			left, right = _parse_score(self.selected_score)
			match_date = _normalize_match_date(str(self.match_date))
			stats_link = _normalize_stats_link(str(self.stats_link))
			midpoint_name = self.selected_midpoint_name
			if midpoint_name == OTHER_MIDPOINT_OPTION:
				midpoint_name = " ".join(str(self.other_midpoint).split()) or OTHER_MIDPOINT_OPTION
		except ValueError as exc:
			await interaction.response.send_message(str(exc), ephemeral=True)
			return

		await interaction.response.defer(ephemeral=True)

		thread, error_message = await self.cog.create_result_post(
			guild=interaction.guild,
			submitter=interaction.user,
			clan_name=self.clan_name,
			opponent_clan_name=self.opponent_clan_name,
			submitter_score=left,
			opponent_score=right,
			match_type=self.selected_match_type,
			match_date=match_date,
			map_name=self.selected_map_name,
			midpoint_name=midpoint_name,
			stats_link=stats_link,
			played_as=self.selected_played_as,
		)
		if thread is None:
			await interaction.followup.send(error_message or "Failed to create the war diary post. Check the forum channel config.", ephemeral=True)
			return

		review_thread, review_error = await self.cog.create_event_review_thread(
			war_diary_thread=thread,
			submitter=interaction.user,
			opponent_clan_name=self.opponent_clan_name,
			map_name=self.selected_map_name,
			midpoint_name=midpoint_name,
			match_date=match_date,
		)
		if review_thread is not None:
			self.cog._link_review_thread(
				clan_name=self.clan_name,
				opponent_clan_name=self.opponent_clan_name,
				match_date=match_date,
				review_thread_id=review_thread.id,
			)
			await interaction.followup.send(
				f"Posted to {thread.mention} and opened event review {review_thread.mention}.",
				ephemeral=True,
			)
			return

		await interaction.followup.send(
			f"Posted to {thread.mention}, but I could not open the event review thread. "
			f"{review_error or 'Please check the review channel permissions.'}",
			ephemeral=True,
		)


class WarDiarySubmissionView(discord.ui.View):
	def __init__(self, cog: "WarDiaryCog", owner_id: int, clans: list[ClanConfig]):
		super().__init__(timeout=300)
		self.cog = cog
		self.owner_id = owner_id
		self.clan_name: str = HOME_CLAN_NAME
		self.opponent_clan_name: Optional[str] = None
		self.selected_score: Optional[str] = None
		self.selected_map_name: Optional[str] = None
		self.selected_midpoint_name: Optional[str] = None
		self.selected_match_type: Optional[str] = None
		self.selected_played_as: Optional[str] = None

		self.opponent_select = OpponentSelect(clans)
		self.opponent_select.set_options(self.clan_name, self.opponent_clan_name)
		self.add_item(self.opponent_select)

		self.map_select = MapSelect()
		self.add_item(self.map_select)

		self.midpoint_select = MidpointSelect()
		self.add_item(self.midpoint_select)

		self.score_select = ScoreSelect()
		self.add_item(self.score_select)

		self.played_as_select = PlayedAsSelect()
		self.add_item(self.played_as_select)

	def is_owner(self, user_id: int) -> bool:
		return self.owner_id == user_id

	def refresh_opponent_options(self) -> None:
		self.opponent_clan_name = None
		self.selected_score = None
		self.selected_match_type = None
		self.opponent_select.set_options(self.clan_name, self.opponent_clan_name)
		self.score_select.set_matchup(self.opponent_clan_name, self.selected_score, self.selected_match_type)
		self.refresh_submit_state()

	def refresh_score_options(self) -> None:
		self.selected_score = None
		self.selected_match_type = None
		self.score_select.set_matchup(self.opponent_clan_name, self.selected_score, self.selected_match_type)
		self.refresh_submit_state()

	def refresh_submit_state(self) -> None:
		ready = bool(
			self.opponent_clan_name
			and self.selected_score
			and self.selected_map_name
			and self.selected_midpoint_name
			and self.selected_match_type
		)
		if not ready:
			self.selected_played_as = None
		self.played_as_select.set_enabled(ready, self.selected_played_as)

	def _build_modal(self) -> StatsLinkModal:
		modal = StatsLinkModal(
				cog=self.cog,
				clan_name=self.clan_name,
				opponent_clan_name=self.opponent_clan_name,
				selected_score=self.selected_score,
			)
		modal.selected_map_name = self.selected_map_name or OTHER_MAP_OPTION
		modal.selected_midpoint_name = self.selected_midpoint_name or OTHER_MIDPOINT_OPTION
		modal.selected_match_type = self.selected_match_type or "Competitive"
		modal.selected_played_as = self.selected_played_as or "Allies"
		return modal


class WarDiaryMainView(discord.ui.View):
	def __init__(self, cog: "WarDiaryCog"):
		super().__init__(timeout=None)
		self.cog = cog

	@discord.ui.button(label="Submit Match Result", style=discord.ButtonStyle.success, custom_id="wardiary:open_submit")
	async def open_submit(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
		if not interaction.guild or not isinstance(interaction.user, discord.Member):
			await interaction.response.send_message("Use this in a server.", ephemeral=True)
			return
		if not _can_submit_member(interaction.user):
			await interaction.response.send_message("You do not have permission to submit war diary results.", ephemeral=True)
			return

		clans = self.cog.load_clans()
		if len(clans) < 2:
			await interaction.response.send_message(
				f"Configure at least two clans in {CLAN_CONFIG_PATH} before using this.",
				ephemeral=True,
			)
			return

		embed = discord.Embed(
			title="Submit War Diary Result",
			description=(
				f"Home clan is fixed as **{HOME_CLAN_NAME}**. Pick the opposing clan, map, midpoint, and combined match type/result. Finally choose **Played as** to open the date and optional stats-link step."
			),
			colour=discord.Colour.blurple(),
		)
		view = WarDiarySubmissionView(self.cog, interaction.user.id, clans)
		await interaction.response.send_message(embed=embed, view=view, ephemeral=True)


class WarDiaryCog(commands.Cog):
	def __init__(self, bot: commands.Bot):
		self.bot = bot
		self._did_initial_ensure = False
		self._state = self._load_state()
		self._ensure_lock = asyncio.Lock()
		self._match_lock = asyncio.Lock()
		self._diaryboard_lock = asyncio.Lock()
		self.ratings_error = None
		self._background_cache: dict[str, bytes] = {}
		self._missing_background_sources: set[str] = set()
		try:
			with open(STATS_STATE_PATH, encoding="utf-8") as handle:
				self._stats_imports = json.load(handle)
			if not isinstance(self._stats_imports, dict):
				raise ValueError("Expected a War Diary stats archive")
		except FileNotFoundError:
			self._stats_imports = {}
		except (OSError, ValueError):
			log.exception("Cannot read %s. Restore the archive and reload War Diary to resume imports.", STATS_STATE_PATH)
			self._stats_archive_unreadable = True
			self._stats_imports = {}

	def _load_state(self) -> dict[str, Any]:
		try:
			if not os.path.exists(STATE_PATH):
				return {}
			with open(STATE_PATH, "r", encoding="utf-8") as handle:
				data = json.load(handle)
			return data if isinstance(data, dict) else {}
		except Exception:
			log.warning("Failed to load war diary state; starting fresh.", exc_info=True)
			return {}

	def _save_state(self) -> bool:
		try:
			self._state["updated_at"] = _utcnow().isoformat()
			atomic_json_dump(STATE_PATH, self._state)
			return True
		except Exception:
			log.warning("Failed to save war diary state.", exc_info=True)
			return False

	def _get_match_records(self) -> list[dict[str, Any]]:
		records = self._state.get("match_threads")
		if isinstance(records, list):
			return records
		records = []
		self._state["match_threads"] = records
		return records

	def _match_identity(self, clan_name: str, opponent_clan_name: str, match_date: str) -> tuple[str, str, str]:
		return (clan_name.casefold(), opponent_clan_name.casefold(), match_date)

	def _find_match_record(self, clan_name: str, opponent_clan_name: str, match_date: str) -> Optional[dict[str, Any]]:
		identity = self._match_identity(clan_name, opponent_clan_name, match_date)
		for record in self._get_match_records():
			record_identity = self._match_identity(
				str(record.get("clan_name") or ""),
				str(record.get("opponent_clan_name") or ""),
				str(record.get("match_date") or ""),
			)
			if record_identity == identity:
				return record
		return None

	def _remove_match_record_by_thread_id(self, thread_id: int) -> bool:
		records = self._get_match_records()
		original_len = len(records)
		records[:] = [record for record in records if _safe_int(record.get("thread_id")) != thread_id]
		return len(records) != original_len

	def _link_review_thread(
		self,
		*,
		clan_name: str,
		opponent_clan_name: str,
		match_date: str,
		review_thread_id: int,
	) -> None:
		record = self._find_match_record(clan_name, opponent_clan_name, match_date)
		if record is None:
			return
		record["review_thread_id"] = review_thread_id
		self._save_state()

	def _store_match_record(
		self,
		*,
		thread_id: int,
		clan_name: str,
		opponent_clan_name: str,
		match_date: str,
		map_name: str,
		midpoint_name: str,
		stats_link: Optional[str],
		played_as: str,
		is_7dr_win: bool,
		submitter_score: int,
		opponent_score: int,
		match_type: str = "Friendly",
	) -> None:
		records = self._get_match_records()
		records[:] = [
			record for record in records
			if self._match_identity(
				str(record.get("clan_name") or ""),
				str(record.get("opponent_clan_name") or ""),
				str(record.get("match_date") or ""),
			) != self._match_identity(clan_name, opponent_clan_name, match_date)
		]
		allies_clan = clan_name if played_as in {"Allies", "British", "Canadians"} else opponent_clan_name
		axis_clan = clan_name if played_as == "Axis" else opponent_clan_name
		records.append(
			{
				"thread_id": thread_id,
				"clan_name": clan_name,
				"opponent_clan_name": opponent_clan_name,
				"match_date": match_date,
				"map_name": map_name,
				"midpoint_name": midpoint_name,
				"stats_link": stats_link,
				"played_as": played_as,
				"allies_clan": allies_clan,
				"axis_clan": axis_clan,
				"is_7dr_win": is_7dr_win,
				"result": f"{submitter_score}-{opponent_score}",
				"match_type": match_type,
			}
		)

	async def _hydrate_export_record(self, record: dict[str, Any]) -> bool:
		"""Backfill export fields that predate their addition to the state file."""
		if (
			"map_name" in record
			and "stats_link" in record
			and _normalize_recorded_result(record.get("result")) is not None
			and record.get("match_type") and record.get("played_as")
		):
			return False

		thread_id = _safe_int(record.get("thread_id"))
		if thread_id is None:
			return False
		thread = await self._get_thread(thread_id)
		if thread is None:
			return False

		try:
			starter_message = await thread.fetch_message(thread.id)
		except Exception:
			log.warning("Failed to read war diary thread %s while building export", thread.id, exc_info=True)
			return False

		map_name = OTHER_MAP_OPTION
		midpoint_name: Optional[str] = None
		stats_link: Optional[str] = None
		result: Optional[str] = None
		if starter_message.embeds:
			embed = starter_message.embeds[0]
			description = embed.description or ""
			result_match = re.search(
				r"(?im)^\*\*[^*]+\*\*\s*(\d+\s*[-:]\s*\d+)\s*\*\*",
				description,
			)
			if result_match:
				result = _normalize_recorded_result(result_match.group(1))
			map_match = re.search(r"(?im)^\*\*Map:\*\*\s*(.+?)\s*$", description)
			if map_match:
				map_name = map_match.group(1).strip()
			midpoint_match = re.search(r"(?im)^\*\*Midpoint:\*\*\s*(.+?)\s*$", description)
			if midpoint_match:
				midpoint_name = midpoint_match.group(1).strip()
			for key, label in (("match_type", "Match type"), ("played_as", "Played as")):
				match = re.search(rf"(?im)^\*\*{label}:\*\*\s*(.+?)\s*$", description)
				if match:
					record.setdefault(key, match.group(1).strip())
			for field in embed.fields:
				if field.name.casefold() != "stats link":
					continue
				link_match = re.search(r"https?://[^\s)>]+", field.value)
				if link_match:
					stats_link = link_match.group(0)
				break

		record.setdefault("map_name", map_name)
		if midpoint_name:
			record.setdefault("midpoint_name", midpoint_name)
		record.setdefault("stats_link", stats_link)
		if result:
			record["result"] = result
		return True

	@staticmethod
	def _crcon_match_api_url(stats_link: str) -> Optional[str]:
		try:
			canonical_link = _canonical_stats_link(stats_link)
		except ValueError:
			return None
		if canonical_link is None:
			return None
		parsed = urlparse(canonical_link)
		if parsed.scheme not in ("http", "https") or not parsed.hostname:
			return None

		# Bifrost links can be shared in the diary without polling retired services.
		if retired_stats_host(parsed.hostname):
			return None
		path = parsed.path or ""
		api_match = re.search(r"(?i)(.*?)/api/get_map_scoreboard/?$", path)
		if api_match:
			map_ids = parse_qs(parsed.query).get("map_id", [])
			if not map_ids or not str(map_ids[0]).isdigit():
				return None
			api_path = f"{api_match.group(1)}/api/get_map_scoreboard"
			game_id = str(map_ids[0])
		else:
			game_match = re.search(r"(?i)(.*?)/games/(\d+)(?:/|$)", path)
			if not game_match:
				return None
			api_path = f"{game_match.group(1)}/api/get_map_scoreboard"
			game_id = game_match.group(2)

		return urlunparse(
			(parsed.scheme, parsed.netloc, api_path, "", urlencode({"map_id": game_id}), "")
		)

	@staticmethod
	def _side_from_player(player: dict[str, Any]) -> Optional[str]:
		raw_team = player.get("team")
		if isinstance(raw_team, dict):
			raw_team = raw_team.get("side") or raw_team.get("name")
		side = str(raw_team or player.get("side") or "").strip().casefold()
		if side in ("allies", "allied"):
			return "allies"
		if side == "axis":
			return "axis"
		return None

	@staticmethod
	def _player_has_clan_tag(player_name: str, clan_name: str) -> bool:
		tag = "".join(character for character in clan_name.casefold() if character.isalnum())
		if not tag or tag == "other":
			return False
		name = player_name.casefold()
		if re.search(rf"(?<![a-z0-9]){re.escape(tag)}(?![a-z0-9])", name):
			return True
		normalized_name = "".join(character for character in name if character.isalnum())
		return normalized_name.startswith(tag)

	@classmethod
	def _determine_clan_sides(
		cls,
		payload: dict[str, Any],
		*,
		clan_name: str,
		opponent_clan_name: str,
		is_clan_win: Optional[bool],
	) -> tuple[Optional[str], Optional[str]]:
		result = payload.get("result", payload)
		if not isinstance(result, dict):
			return None, None

		score = result.get("result")
		if isinstance(score, dict) and is_clan_win is not None:
			allied_score = _safe_int(score.get("allied"))
			axis_score = _safe_int(score.get("axis"))
			if allied_score is not None and axis_score is not None and allied_score != axis_score:
				allies_won = allied_score > axis_score
				clan_is_allies = allies_won == is_clan_win
				if clan_is_allies:
					return clan_name, opponent_clan_name
				return opponent_clan_name, clan_name

		players = result.get("player_stats")
		if not isinstance(players, list):
			return None, None

		votes: dict[str, dict[str, int]] = {
			clan_name: {"allies": 0, "axis": 0},
			opponent_clan_name: {"allies": 0, "axis": 0},
		}
		for player in players:
			if not isinstance(player, dict):
				continue
			side = cls._side_from_player(player)
			if side is None:
				continue
			player_name = str(player.get("player") or player.get("name") or "")
			for candidate in votes:
				if cls._player_has_clan_tag(player_name, candidate):
					votes[candidate][side] += 1

		def voted_side(candidate: str) -> Optional[str]:
			allies = votes[candidate]["allies"]
			axis = votes[candidate]["axis"]
			if allies == axis:
				return None
			return "allies" if allies > axis else "axis"

		clan_side = voted_side(clan_name)
		opponent_side = voted_side(opponent_clan_name)
		if clan_side and opponent_side and clan_side == opponent_side:
			return None, None
		if clan_side is None and opponent_side is not None:
			clan_side = "axis" if opponent_side == "allies" else "allies"
		if opponent_side is None and clan_side is not None:
			opponent_side = "axis" if clan_side == "allies" else "allies"
		if clan_side is None or opponent_side is None:
			return None, None
		return (
			clan_name if clan_side == "allies" else opponent_clan_name,
			clan_name if clan_side == "axis" else opponent_clan_name,
		)

	@staticmethod
	async def _url_has_only_public_addresses(url: str) -> bool:
		hostname = urlparse(url).hostname
		if not hostname:
			return False

		def resolve() -> list[tuple[Any, ...]]:
			return socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)

		try:
			addresses = await asyncio.to_thread(resolve)
		except socket.gaierror:
			return False
		if not addresses:
			return False
		for address in addresses:
			try:
				if not ipaddress.ip_address(address[4][0]).is_global:
					return False
			except (ValueError, IndexError):
				return False
		return True

	async def _fetch_crcon_match(self, api_url: str) -> Optional[dict[str, Any]]:
		if not await self._url_has_only_public_addresses(api_url):
			log.warning("Refusing non-public or unresolvable CRCON match URL: %s", api_url)
			return None

		def request() -> Optional[dict[str, Any]]:
			try:
				import requests
			except ImportError:
				log.warning("The requests package is unavailable; CRCON side detection is disabled")
				return None
			try:
				response = requests.get(
					api_url,
					headers={
						"Accept": "application/json,text/plain,*/*",
						"User-Agent": CRCON_USER_AGENT,
					},
					timeout=12,
					allow_redirects=False,
				)
			except requests.RequestException as exc:
				log.warning("CRCON match endpoint is unavailable: %s (%s)", api_url, exc)
				return None
			if response.status_code != 200:
				log.warning(
					"CRCON match endpoint returned HTTP %s: %s",
					response.status_code,
					api_url,
				)
				return None
			if len(response.content) > MAX_CRCON_RESPONSE_BYTES:
				log.warning("CRCON match response is too large: %s", api_url)
				return None
			try:
				payload = response.json()
			except (ValueError, requests.RequestException) as exc:
				log.warning("CRCON match endpoint returned invalid JSON: %s (%s)", api_url, exc)
				return None
			return payload if isinstance(payload, dict) else None

		try:
			return await asyncio.to_thread(request)
		except Exception:
			log.info("Could not inspect CRCON match at %s", api_url, exc_info=True)
			return None

	async def _hydrate_crcon_sides(self, record: dict[str, Any]) -> bool:
		if record.get("allies_clan") and record.get("axis_clan"):
			return False
		stats_link = str(record.get("stats_link") or "").strip()
		api_url = self._crcon_match_api_url(stats_link)
		if api_url is None:
			return False
		payload = await self._fetch_crcon_match(api_url)
		if payload is None:
			return False

		is_clan_win_value = record.get("is_7dr_win")
		is_clan_win = is_clan_win_value if isinstance(is_clan_win_value, bool) else None
		allies_clan, axis_clan = self._determine_clan_sides(
			payload,
			clan_name=str(record.get("clan_name") or HOME_CLAN_NAME),
			opponent_clan_name=str(record.get("opponent_clan_name") or ""),
			is_clan_win=is_clan_win,
		)
		if not allies_clan or not axis_clan:
			return False
		record["allies_clan"] = allies_clan
		record["axis_clan"] = axis_clan
		return True

	def _build_export_csv(self) -> bytes:
		output = io.StringIO(newline="")
		writer = csv.writer(output)
		writer.writerow(
			[
				"match_date",
				"map",
				"midpoint",
				"clans_played",
				"result",
				"played_as",
				"allies_clan",
				"axis_clan",
				"stats_link",
			]
		)

		def sort_key(record: dict[str, Any]) -> tuple[datetime, str]:
			match_date = str(record.get("match_date") or "")
			try:
				parsed = datetime.strptime(match_date, "%d/%m/%y")
			except ValueError:
				parsed = datetime.max
			return parsed, str(record.get("opponent_clan_name") or "").casefold()

		for record in sorted(self._get_match_records(), key=sort_key):
			clan_name = str(record.get("clan_name") or HOME_CLAN_NAME)
			opponent = str(record.get("opponent_clan_name") or "")
			result = _spreadsheet_result(record.get("result"))
			if not result and isinstance(record.get("is_7dr_win"), bool):
				result = "Win" if record["is_7dr_win"] else "Loss"
			writer.writerow(
				[
					str(record.get("match_date") or ""),
					str(record.get("map_name") or OTHER_MAP_OPTION),
					str(record.get("midpoint_name") or ""),
					f"{clan_name} vs {opponent}",
					result,
					str(record.get("played_as") or ""),
					str(record.get("allies_clan") or ""),
					str(record.get("axis_clan") or ""),
					_display_stats_link(str(record.get("stats_link") or "")) or "",
				]
			)
		return output.getvalue().encode("utf-8-sig")

	def _count_recorded_7dr_wins(self) -> int:
		count = 0
		for record in self._get_match_records():
			if bool(record.get("is_7dr_win")):
				count += 1
		return count

	async def _find_existing_match_thread(
		self,
		*,
		clan_name: str,
		opponent_clan_name: str,
		match_date: str,
	) -> Optional[discord.Thread]:
		record = self._find_match_record(clan_name, opponent_clan_name, match_date)
		if record is None:
			return None
		thread_id = _safe_int(record.get("thread_id"))
		if thread_id is None:
			return None
		thread = await self._get_thread(thread_id)
		if thread is not None:
			return thread
		if self._remove_match_record_by_thread_id(thread_id):
			self._save_state()
		return None

	def _clear_deleted_thread_state(self, thread_id: int) -> bool:
		changed = False
		if _safe_int(self._state.get("submission_thread_id")) == thread_id:
			self._state.pop("submission_thread_id", None)
			self._state.pop("submission_message_id", None)
			changed = True
		if self._remove_match_record_by_thread_id(thread_id):
			changed = True
		if changed:
			self._save_state()
		return changed

	def _is_submission_thread_message(self, message: discord.Message) -> bool:
		channel = message.channel
		if not isinstance(channel, discord.Thread):
			return False
		submission_thread_id = _safe_int(self._state.get("submission_thread_id"))
		if submission_thread_id is None or channel.id != submission_thread_id:
			return False
		submission_message_id = _safe_int(self._state.get("submission_message_id"))
		if submission_message_id is not None and message.id == submission_message_id:
			return False
		return True

	def load_clans(self) -> list[ClanConfig]:
		try:
			if not os.path.exists(CLAN_CONFIG_PATH):
				return []
			with open(CLAN_CONFIG_PATH, "r", encoding="utf-8") as handle:
				raw = json.load(handle)
		except Exception:
			log.warning("Failed to read clan config from %s", CLAN_CONFIG_PATH, exc_info=True)
			return []

		if isinstance(raw, dict):
			entries = raw.get("clans", [])
		elif isinstance(raw, list):
			entries = raw
		else:
			return []

		clans: list[ClanConfig] = []
		seen: set[str] = set()
		for entry in entries:
			if isinstance(entry, str):
				name = entry.strip()
			elif isinstance(entry, dict):
				name = str(entry.get("name") or "").strip()
			else:
				continue

			if not name or name in seen:
				continue
			clans.append(ClanConfig(name=name))
			seen.add(name)
		return clans

	async def cog_load(self) -> None:
		self.bot.add_view(WarDiaryMainView(self))
		self.import_match_stats.start()
		self.capture_ratings.start()
		self.post_monthly_diaryboard.start()

	async def cog_unload(self) -> None:
		self.import_match_stats.cancel()
		self.capture_ratings.cancel()
		self.post_monthly_diaryboard.cancel()

	@tasks.loop(time=hll_ratings.CAPTURE_TIME)
	async def capture_ratings(self) -> None:
		await self._refresh_ratings()

	async def _refresh_ratings(self, *, manual: bool = False) -> str | None:
		today = datetime.now(hll_ratings.UK).date()
		try:
			saved = await hll_ratings.refresh(manual=manual)
			if saved:
				self.ratings_error = None
			if not manual:
				return None
			board = await asyncio.to_thread(hll_ratings.standings, today)
			if board["day"] != today.isoformat():
				return "Today's refresh has already started or failed. No snapshot is available yet. The next attempt is tomorrow."
			count = len(board["rows"])
			rated = sum(row["hscore"] is not None for row in board["rows"])
			status = "Saved" if saved else "Already saved"
			return (f"{status} the {today:%d %b %Y} snapshot for {count} players ({rated} with H-Scores). "
			        f"Run `/diaryboard month:{today:%b %Y}` for a new poster. Gains need two separate days.")
		except Exception as exc:
			log.warning("HLL Records snapshot unavailable: %s", exc, exc_info=True)
			self.ratings_error = (str(exc) if isinstance(exc, ValueError) and str(exc).startswith(("HLL Records returned HTTP ", "No mapped Basic Trained members"))
			                      else "The latest HLL Records update failed.")
			return f"{self.ratings_error} Check the bot logs. Failed API requests count towards the daily limit."

	@app_commands.command(name="refreshratings", description="Use today's HLL Records refresh now instead of 23:50 UK time.")
	@app_commands.guilds(discord.Object(id=MAIN_GUILD_ID))
	@app_commands.default_permissions(administrator=True)
	async def refreshratings(self, interaction: discord.Interaction) -> None:
		if interaction.guild_id != MAIN_GUILD_ID or not interaction.permissions.administrator:
			await interaction.response.send_message("Only 7DR administrators can refresh ratings.", ephemeral=True)
			return
		await interaction.response.defer(ephemeral=True, thinking=True)
		reply = await self._refresh_ratings(manual=True)
		await interaction.followup.send(reply, ephemeral=True)

	@capture_ratings.before_loop
	async def before_capture_ratings(self) -> None:
		await self.bot.wait_until_ready()
		await self.capture_ratings()  # Catch up only between 23:50 and UK midnight.

	@tasks.loop(minutes=5)
	async def import_match_stats(self) -> None:
		if getattr(self, "_stats_archive_unreadable", False):
			return
		import aiohttp
		import ssl
		from war_diary_stats import SCORES, PublicResolver, archived_match_id, enrich_archive, fetch_export, source_url, sources
		try:
			async with self._match_lock:
				changed = False
				for record in self._get_match_records():
					changed = await self._hydrate_export_record(record) or changed
				if changed:
					self._save_state()
				linked = sources(self._get_match_records(), cached_imports=self._stats_imports)
			tls = ssl.create_default_context()
			tls.set_alpn_protocols(["http/1.1"])
			tls.post_handshake_auth = True
			async with aiohttp.ClientSession(
				connector=aiohttp.TCPConnector(resolver=PublicResolver(), ssl=tls),
				timeout=aiohttp.ClientTimeout(total=30), trust_env=False,
				headers={"User-Agent": CRCON_USER_AGENT},
			) as session:
				for source, records in linked.items():
					if len(records) != 1:
						continue
					previous = self._stats_imports.get(source, {})
					cached = bool(previous.get("updated_at") and previous.get("rows"))
					archive = cached and archived_match_id(source)
					target = source_url(source) if archive else source
					rerouted = target != previous.get("attempted_source", source)
					backfill = cached and ("combat" not in previous["rows"][0] or
					                       (archive and (rerouted or previous.get("error")) and
					                        any(row.get(key) is None for row in previous["rows"] for key in SCORES)))
					# Older exports were cached before weapon breakdowns were collected.
					weapon_backfill = cached and "weapons" not in previous["rows"][0]
					first_weapon_attempt = weapon_backfill and not previous.get("weapons_attempted")
					if archive and not (backfill or first_weapon_attempt or (weapon_backfill and previous.get("error"))):
						continue
					try:
						age = (_utcnow() - datetime.fromisoformat(previous["attempted_at"])).total_seconds()
						first_backfill = backfill and not previous.get("score_attempted")
						retry_after = 900 if previous.get("error") and not archive else 86400
						if not rerouted and not first_backfill and not first_weapon_attempt and age < retry_after:
							continue
					except (KeyError, ValueError, TypeError):
						pass
					now = _utcnow().isoformat()
					try:
						rows = await fetch_export(session, target)
						updated = {"rows": rows, "updated_at": now, "attempted_at": now, "error": None}
						if archive:
							updated.update(rows=enrich_archive(previous["rows"], rows), updated_at=previous["updated_at"])
					except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError, TypeError) as exc:
						updated = {**previous, "attempted_at": now, "error": str(exc)[:200]}
						log.warning("War Diary stats import failed for %s: %s", target, exc)
					updated["attempted_source"] = target
					updated["weapons_attempted"] = True
					if backfill:
						updated["score_attempted"] = True
					atomic_json_dump(STATS_STATE_PATH, {**self._stats_imports, source: updated})
					self._stats_imports[source] = updated
		except Exception:
			log.exception("War Diary stats refresh failed; will retry")

	@import_match_stats.before_loop
	async def before_import_match_stats(self) -> None:
		await self.bot.wait_until_ready()

	def get_kills_leaderboard(self, *, year: int | None = None, month: int | None = None) -> dict[str, Any]:
		from clan_t17_lookup import CLAN_T17_MAP_FILE
		from cogs.t17_role_vips import ROLE_NAME as BASIC_TRAINED_ROLE
		from war_diary_stats import leaderboard
		known_ids = set()
		try:
			with open(CLAN_T17_MAP_FILE, encoding="utf-8") as handle:
				mapping = json.load(handle)
			for member in mapping.get("resolved_members", {}).values():
				if not isinstance(member, dict) or member.get("guild_id") != MAIN_GUILD_ID:
					continue
				player_id = str(member.get("t17_id") or "").strip()
				if player_id and member.get("role_name") == BASIC_TRAINED_ROLE:
					known_ids.add(player_id)
		except (OSError, ValueError, AttributeError):
			pass
		return leaderboard(self._get_match_records(), getattr(self, "_stats_imports", {}), known_ids, year=year, month=month)

	@commands.Cog.listener()
	async def on_ready(self) -> None:
		if self._did_initial_ensure:
			return
		self._did_initial_ensure = True
		await self.ensure_submission_post()

	@commands.Cog.listener()
	async def on_thread_delete(self, thread: discord.Thread) -> None:
		self._clear_deleted_thread_state(thread.id)

	@commands.Cog.listener()
	async def on_message(self, message: discord.Message) -> None:
		if message.author.bot:
			return
		if not self._is_submission_thread_message(message):
			return

		try:
			await message.delete()
		except discord.Forbidden:
			log.info("Could not delete a message in the war diary submission thread because the bot lacks Manage Messages")
		except discord.NotFound:
			return
		except Exception:
			log.warning("Failed to delete a message from the war diary submission thread", exc_info=True)

	def _submission_embed(self) -> discord.Embed:
		clans = self.load_clans()
		embed = discord.Embed(
			title="War Diary Match Submission",
			colour=discord.Colour.green(),
			timestamp=_utcnow(),
		)
		embed.add_field(
			name="How To Submit",
			value=(
				"1. Click the Submit Match Result button.\n"
				"2. Select the opposing clan.\n"
				"3. Select the played map, or choose Other to use the blank scoreboard background.\n"
				"4. Select whether the match was Competitive or Friendly.\n"
				"5. Select the result.\n"
				"6. Choose Played as: Axis, Allies, British, or Canadians. This opens the final form.\n"
				"7. Enter the date, optionally paste the stats link, and click Submit! Wait 20/30 seconds for the thread to appear, especially the GIF ones."
			),
			inline=False,
		)
		embed.set_image(url=SUBMISSION_EMBED_GIF_URL)
		embed.set_footer(text=os.path.basename(CLAN_CONFIG_PATH))
		return embed

	async def _get_forum_channel(self) -> Optional[discord.ForumChannel]:
		if not WAR_DIARY_FORUM_CHANNEL_ID:
			return None
		channel = self.bot.get_channel(WAR_DIARY_FORUM_CHANNEL_ID)
		if channel is None:
			try:
				channel = await self.bot.fetch_channel(WAR_DIARY_FORUM_CHANNEL_ID)
			except Exception:
				log.exception("Failed to fetch war diary forum channel")
				return None
		return channel if isinstance(channel, discord.ForumChannel) else None

	async def _get_event_review_channel(
		self,
	) -> Optional[discord.TextChannel | discord.ForumChannel]:
		channel = self.bot.get_channel(EVENT_REVIEW_CHANNEL_ID)
		if channel is None:
			try:
				channel = await self.bot.fetch_channel(EVENT_REVIEW_CHANNEL_ID)
			except Exception:
				log.exception("Failed to fetch event review channel")
				return None
		if isinstance(channel, (discord.TextChannel, discord.ForumChannel)):
			return channel
		return None

	async def create_event_review_thread(
		self,
		*,
		war_diary_thread: discord.Thread,
		submitter: discord.Member,
		opponent_clan_name: str,
		map_name: str,
		midpoint_name: str,
		match_date: str,
	) -> tuple[Optional[discord.Thread], Optional[str]]:
		channel = await self._get_event_review_channel()
		if channel is None:
			return None, "I could not access the configured event review channel."

		thread_name = _event_review_thread_name(opponent_clan_name, map_name, match_date)
		intro = (
			f"Discussion for the {HOME_CLAN_NAME} vs {opponent_clan_name} match on "
			f"{map_name} at {midpoint_name}, played {match_date}.\n"
			f"War Diary result: {war_diary_thread.mention}\n\n"
			"Run `/transcript` in this thread to download the full discussion as a text file."
		)
		reason = f"War Diary event review created by {submitter} ({submitter.id})"
		try:
			if isinstance(channel, discord.ForumChannel):
				created = await channel.create_thread(
					name=thread_name,
					content=intro,
					auto_archive_duration=EVENT_REVIEW_AUTO_ARCHIVE_MINUTES,
					allowed_mentions=discord.AllowedMentions.none(),
					reason=reason,
				)
				thread, _message = self._extract_created_post(created)
				if thread is None:
					return None, "Discord created the review post but did not return its thread."
				return thread, None

			thread = await channel.create_thread(
				name=thread_name,
				type=discord.ChannelType.public_thread,
				auto_archive_duration=EVENT_REVIEW_AUTO_ARCHIVE_MINUTES,
				reason=reason,
			)
		except (discord.Forbidden, discord.HTTPException):
			log.exception("Failed creating event review thread in channel %s", EVENT_REVIEW_CHANNEL_ID)
			return None, "Please check Create Public Threads and Send Messages in Threads permissions."

		try:
			await thread.send(content=intro, allowed_mentions=discord.AllowedMentions.none())
		except (discord.Forbidden, discord.HTTPException):
			log.warning(
				"Created event review thread %s but could not post its introduction",
				thread.id,
				exc_info=True,
			)
		return thread, None

	async def _get_thread(self, thread_id: int) -> Optional[discord.Thread]:
		channel = self.bot.get_channel(thread_id)
		if isinstance(channel, discord.Thread):
			return channel
		try:
			fetched = await self.bot.fetch_channel(thread_id)
		except Exception:
			return None
		return fetched if isinstance(fetched, discord.Thread) else None

	def _normalize_tag_name(self, value: str) -> str:
		return " ".join((value or "").split()).casefold()

	def _find_forum_tag(
		self,
		forum: discord.ForumChannel,
		*,
		tag_name: str,
	) -> Optional[discord.ForumTag]:
		target = self._normalize_tag_name(tag_name)
		if not target:
			return None

		for tag in forum.available_tags:
			if self._normalize_tag_name(tag.name) == target:
				return tag
		return None

	def _can_create_forum_tags(self, forum: discord.ForumChannel) -> bool:
		bot_user = self.bot.user
		if bot_user is None:
			return False
		member = forum.guild.get_member(bot_user.id)
		if member is None:
			return False
		permissions = forum.permissions_for(member)
		return permissions.manage_channels

	async def _get_or_create_forum_tag(
		self,
		forum: discord.ForumChannel,
		*,
		tag_name: str,
	) -> Optional[discord.ForumTag]:
		existing_tag = self._find_forum_tag(forum, tag_name=tag_name)
		if existing_tag is not None:
			return existing_tag

		tag_name = " ".join((tag_name or "").split())
		if not tag_name:
			return None
		if not self._can_create_forum_tags(forum):
			log.info("Skipping forum tag creation for '%s' because the bot lacks Manage Channels in the forum", tag_name)
			return None

		try:
			created_tag = await forum.create_tag(name=tag_name)
		except discord.Forbidden:
			log.info("Skipping forum tag creation for '%s' because Discord denied permission", tag_name)
			return None
		except Exception:
			log.warning("Failed to create forum tag '%s'", tag_name, exc_info=True)
			return self._find_forum_tag(forum, tag_name=tag_name)
		return created_tag

	def _extract_created_post(self, created: Any) -> tuple[Optional[discord.Thread], Optional[discord.Message]]:
		thread = getattr(created, "thread", None)
		message = getattr(created, "message", None)

		if isinstance(thread, discord.Thread):
			return thread, message if isinstance(message, discord.Message) else None
		if isinstance(created, tuple) and len(created) == 2:
			maybe_thread, maybe_message = created
			return (
				maybe_thread if isinstance(maybe_thread, discord.Thread) else None,
				maybe_message if isinstance(maybe_message, discord.Message) else None,
			)
		if isinstance(created, discord.Thread):
			return created, None
		return None, None

	async def ensure_submission_post(self) -> None:
		async with self._ensure_lock:
			forum = await self._get_forum_channel()
			if forum is None:
				return

			embed = self._submission_embed()
			view = WarDiaryMainView(self)
			thread_id = _safe_int(self._state.get("submission_thread_id"))
			message_id = _safe_int(self._state.get("submission_message_id"))

			if thread_id and message_id:
				thread = await self._get_thread(thread_id)
				if thread is not None:
					try:
						if thread.archived:
							await thread.edit(archived=False, locked=False)
					except Exception:
						pass
					try:
						message = await thread.fetch_message(message_id)
						await message.edit(content="Open the submission flow below.", embed=embed, view=view)
						return
					except discord.NotFound:
						self._state.pop("submission_thread_id", None)
						self._state.pop("submission_message_id", None)
						self._save_state()
					except Exception:
						log.exception("Failed updating existing war diary submission post")
						return

			try:
				created = await forum.create_thread(
					name=_truncate_thread_name(SUBMISSION_POST_NAME),
					content="Open the submission flow below.",
					embed=embed,
					view=view,
					applied_tags=[],
					auto_archive_duration=SUBMISSION_POST_AUTO_ARCHIVE_MINUTES,
				)
			except Exception:
				log.exception("Failed to create war diary submission post")
				return

			thread, message = self._extract_created_post(created)
			if thread is None:
				log.warning("War diary submission post was created but thread details were unavailable")
				return

			self._state["submission_thread_id"] = thread.id
			if message is not None:
				self._state["submission_message_id"] = message.id
			self._save_state()

	def _build_result_embed(
		self,
		*,
		submitter_clan_name: str,
		opponent_clan_name: str,
		submitter_score: int,
		opponent_score: int,
		match_type: str,
		match_date: str,
		map_name: str,
		midpoint_name: str,
		filename: str,
		submitter: discord.Member,
		stats_link: Optional[str],
		played_as: str,
	) -> discord.Embed:
		description = (
			f"**{submitter_clan_name}** {submitter_score}-{opponent_score} **{opponent_clan_name}**\n"
			f"**Match type:** {match_type}\n"
			f"**Date:** {match_date}"
		)
		if map_name != OTHER_MAP_OPTION:
			description += f"\n**Map:** {map_name}"
		description += f"\n**Midpoint:** {midpoint_name}"
		description += f"\n**Played as:** {played_as}"

		embed = discord.Embed(
			title="War Diary Result",
			description=description,
			colour=discord.Colour.blurple(),
			timestamp=_utcnow(),
		)
		embed.add_field(name="Submitted by", value=submitter.mention, inline=False)
		if stats_link:
			display_link = _display_stats_link(stats_link) or stats_link
			embed.add_field(name="Stats link", value=f"[Open match stats]({display_link})", inline=False)
		embed.set_image(url=f"attachment://{filename}")
		return embed

	def _load_background_bytes(self, source: str) -> Optional[bytes]:
		cached = self._background_cache.get(source)
		if cached is not None:
			return cached
		if source in self._missing_background_sources:
			return None

		try:
			with open(source, "rb") as handle:
				data = handle.read()
		except FileNotFoundError:
			self._missing_background_sources.add(source)
			log.info("War diary background file not found at %s; falling back to local background.", source)
			return None
		except Exception:
			self._missing_background_sources.add(source)
			log.warning("Failed to load war diary background from %s; falling back to local background.", source, exc_info=True)
			return None

		self._background_cache[source] = data
		return data

	def _fallback_background_sources(self) -> list[str]:
		sources: list[str] = []
		if os.path.exists(BACKGROUND_IMAGE_PATH):
			sources.append(BACKGROUND_IMAGE_PATH)
		if os.path.exists(BACKGROUND_GIF_PATH):
			sources.append(BACKGROUND_GIF_PATH)
		if RESULT_BACKGROUND_PATH not in sources:
			sources.append(RESULT_BACKGROUND_PATH)
		return sources

	def _select_result_background(self, *, prefer_gif: bool, map_name: str) -> tuple[str, str]:
		if prefer_gif and os.path.exists(BACKGROUND_GIF_PATH):
			return BACKGROUND_GIF_PATH, ".gif"

		if map_name != OTHER_MAP_OPTION:
			map_image_file = WAR_DIARY_MAP_IMAGE_FILES.get(map_name)
			if map_image_file:
				map_image_path = os.path.join(MAP_IMAGES_DIR, map_image_file)
				if os.path.exists(map_image_path):
					return map_image_path, _media_extension(map_image_path) or ".png"

		if os.path.exists(BACKGROUND_IMAGE_PATH):
			return BACKGROUND_IMAGE_PATH, ".png"
		if os.path.exists(BACKGROUND_GIF_PATH):
			return BACKGROUND_GIF_PATH, ".gif"

		configured_ext = _media_extension(RESULT_BACKGROUND_PATH)
		return RESULT_BACKGROUND_PATH, ".gif" if configured_ext == ".gif" else ".png"

	def _render_result_image(
		self,
		*,
		submitter_clan_name: str,
		opponent_clan_name: str,
		submitter_score: int,
		opponent_score: int,
		match_type: str,
		match_date: str,
		map_name: str,
		prefer_gif: bool,
	) -> tuple[bytes, str]:
		from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageSequence

		width = 1600
		height = 900
		background_source, output_extension = self._select_result_background(prefer_gif=prefer_gif, map_name=map_name)
		use_gif_background = _media_extension(background_source) == ".gif"
		background_bytes = self._load_background_bytes(background_source)
		if background_bytes is None:
			for fallback_source in self._fallback_background_sources():
				if fallback_source == background_source:
					continue
				background_bytes = self._load_background_bytes(fallback_source)
				if background_bytes is not None:
					background_source = fallback_source
					use_gif_background = _media_extension(background_source) == ".gif"
					output_extension = ".gif" if use_gif_background else ".png"
					break

		source_frames = []
		durations = []
		if background_bytes:
			try:
				with Image.open(io.BytesIO(background_bytes)) as source_media:
					if use_gif_background:
						source_frames = [frame.copy() for frame in ImageSequence.Iterator(source_media)]
						durations = [frame.info.get("duration", source_media.info.get("duration", 100)) for frame in ImageSequence.Iterator(source_media)]
					else:
						source_frames = [source_media.convert("RGBA")]
						durations = [100]
			except Exception:
				log.warning("Failed to render war diary background from %s", background_source, exc_info=True)

		if not source_frames:
			source_frames = [Image.new("RGBA", (width, height), (18, 24, 38, 255))]
			durations = [100]

		def load_font(size: int):
			try:
				return ImageFont.truetype(FONT_PATH, size)
			except Exception:
				return ImageFont.load_default()

		def fit_font(text: str, max_width: int, start_size: int, min_size: int):
			for size in range(start_size, min_size - 1, -2):
				font = load_font(size)
				bbox = reference_draw.textbbox((0, 0), text, font=font)
				if (bbox[2] - bbox[0]) <= max_width:
					return font
			return load_font(min_size)

		reference_frame = ImageOps.fit(source_frames[0].convert("RGBA"), (width, height), method=Image.Resampling.LANCZOS)
		reference_draw = ImageDraw.Draw(reference_frame)
		text_fill = (255, 255, 255, 255)

		score_font = fit_font(f"{submitter_score} - {opponent_score}", int(width * 0.35), 170, 48)
		clan_font = fit_font(
			submitter_clan_name if len(submitter_clan_name) >= len(opponent_clan_name) else opponent_clan_name,
			int(width * 0.28),
			80,
			24,
		)
		date_font = fit_font(match_date, int(width * 0.28), 80, 24)
		match_type_font = fit_font(match_type, int(width * 0.28), 80, 24)

		center_y = height // 2
		rendered_frames: list[Image.Image] = []
		for frame in source_frames:
			base = ImageOps.fit(frame.convert("RGBA"), (width, height), method=Image.Resampling.LANCZOS)
			overlay = Image.new("RGBA", (width, height), (8, 12, 20, 140))
			base = Image.alpha_composite(base, overlay)
			draw = ImageDraw.Draw(base)
			draw.text((width * 0.24, center_y), submitter_clan_name, font=clan_font, fill=text_fill, anchor="lm")
			draw.text((width // 2, center_y), f"{submitter_score} - {opponent_score}", font=score_font, fill=text_fill, anchor="mm")
			draw.text((width * 0.76, center_y), opponent_clan_name, font=clan_font, fill=text_fill, anchor="rm")
			draw.text((width // 2, center_y - 190), match_type, font=match_type_font, fill=text_fill, anchor="mm")
			draw.text((width // 2, center_y + 190), match_date, font=date_font, fill=text_fill, anchor="mm")
			rendered_frames.append(base)

		out = io.BytesIO()
		first_frame = rendered_frames[0]
		if output_extension == ".gif":
			first_frame.save(
				out,
				format="GIF",
				save_all=True,
				append_images=rendered_frames[1:],
				duration=durations[: len(rendered_frames)] or 100,
				loop=0,
				disposal=2,
			)
		else:
			first_frame.save(out, format="PNG")
		out.seek(0)
		return out.getvalue(), output_extension

	async def _edit_entry(self, interaction: discord.Interaction, thread_id: int, changes: dict[str, Any]) -> str:
		async with self._match_lock:
			record = next((row for row in self._get_match_records() if _safe_int(row.get("thread_id")) == thread_id), None)
			if record is None:
				raise ValueError("That post is not a saved War Diary entry.")
			thread = await self._get_thread(thread_id)
			if thread is None or thread.parent_id != WAR_DIARY_FORUM_CHANNEL_ID or thread.guild.id != interaction.guild.id:
				raise ValueError("Choose a result post in this server's War Diary forum.")
			await self._hydrate_export_record(record)
			updated = _corrected_record(record, changes)
			existing = self._find_match_record(str(updated.get("clan_name") or HOME_CLAN_NAME), updated["opponent_clan_name"], updated["match_date"])
			if existing is not None and existing is not record:
				raise ValueError("Another entry already has that opponent and date.")
			starter = await thread.fetch_message(thread.id)
			left, right = map(int, updated["result"].split("-"))
			image, extension = await asyncio.to_thread(
				self._render_result_image,
				submitter_clan_name=HOME_CLAN_NAME, opponent_clan_name=updated["opponent_clan_name"],
				submitter_score=left, opponent_score=right, match_type=updated["match_type"],
				match_date=updated["match_date"], map_name=updated["map_name"], prefer_gif=False,
			)
			filename = f"wardiary_{left}_{right}{extension}"
			embed = self._build_result_embed(
				submitter_clan_name=HOME_CLAN_NAME, opponent_clan_name=updated["opponent_clan_name"],
				submitter_score=left, opponent_score=right, match_type=updated["match_type"],
				match_date=updated["match_date"], map_name=updated["map_name"], midpoint_name=updated["midpoint_name"],
				filename=filename, submitter=interaction.user, stats_link=updated["stats_link"], played_as=updated["played_as"],
			)
			if starter.embeds:
				for field in starter.embeds[0].fields:
					if field.name == "Submitted by":
						embed.set_field_at(0, name="Submitted by", value=field.value, inline=False)
			embed.set_footer(text=f"Corrected by {interaction.user.display_name}")
			content = f"Match type: {updated['match_type']}\nMatch date: {updated['match_date']}\nMidpoint: {updated['midpoint_name']}\nPlayed as: {updated['played_as']}"
			name = _truncate_thread_name(f"{HOME_CLAN_NAME} {left} - {right} {updated['opponent_clan_name']}")
			original_name, original_tags = thread.name, list(thread.applied_tags)
			tags = [tag for tag in original_tags if tag.name not in WAR_DIARY_MAP_OPTIONS]
			if updated["map_name"] != OTHER_MAP_OPTION:
				tag = await self._get_or_create_forum_tag(thread.parent, tag_name=updated["map_name"])
				if tag:
					tags.append(tag)
			archived, locked = thread.archived, thread.locked
			try:
				if archived or locked:
					await thread.edit(archived=False, locked=False)
				await thread.edit(name=name, applied_tags=tags)
				try:
					await starter.edit(content=content, embed=embed, attachments=[discord.File(io.BytesIO(image), filename=filename)], allowed_mentions=discord.AllowedMentions.none())
				except Exception:
					await thread.edit(name=original_name, applied_tags=original_tags)
					raise
				updated["edited_by"] = interaction.user.id
				updated["edited_at"] = _utcnow().isoformat()
				record.clear()
				record.update(updated)
				if not self._save_state():
					return f"Corrected {thread.mention}, but the saved-state write failed. Contact an administrator before restarting the bot."
			finally:
				if archived or locked:
					try:
						await thread.edit(archived=archived, locked=locked)
					except discord.HTTPException:
						log.warning("Could not restore archive state for edited War Diary post %s", thread_id)
			web = getattr(self.bot, "frontline_web", None)
			if web is not None:
				web._dashboard_cache = (0.0, None)
			review_id = _safe_int(record.get("review_thread_id"))
			if review_id:
				review = await self._get_thread(review_id)
				if review is not None:
					try:
						await review.edit(name=_event_review_thread_name(updated["opponent_clan_name"], updated["map_name"], updated["match_date"]))
					except discord.HTTPException:
						return f"Corrected {thread.mention}. Its review thread title could not be updated."
			return f"Corrected {thread.mention}. Exports and the leaderboard now use the corrected entry."

	@app_commands.command(name="wardiary_edit", description="Correct a saved War Diary result post.")
	@app_commands.guild_only()
	@app_commands.describe(
		entry="War Diary post link or thread ID; omit when inside its result thread",
		opponent="Correct opposing clan", match_date="Correct date (DD/MM/YY)", map_name="Correct map",
		midpoint="Correct midpoint", result="7DR score first, e.g. 3-2", match_type="Competitive or Friendly",
		played_as="Axis, Allies, British, or Canadians", stats_link="Correct match-specific stats link",
		clear_stats_link="Remove the current stats link",
	)
	@app_commands.choices(
		match_type=[app_commands.Choice(name=value, value=value) for value in MATCH_TYPE_OPTIONS],
		played_as=[app_commands.Choice(name=value, value=value) for value in PLAYED_AS_OPTIONS],
		map_name=[app_commands.Choice(name=value, value=value) for value in WAR_DIARY_MAP_OPTIONS],
	)
	async def wardiary_edit(
		self, interaction: discord.Interaction, entry: Optional[str] = None, opponent: Optional[str] = None,
		match_date: Optional[str] = None, map_name: Optional[str] = None, midpoint: Optional[str] = None,
		result: Optional[str] = None, match_type: Optional[str] = None, played_as: Optional[str] = None,
		stats_link: Optional[str] = None, clear_stats_link: bool = False,
	) -> None:
		if not isinstance(interaction.user, discord.Member) or not _can_edit_member(interaction.user):
			await interaction.response.send_message("You do not have permission to edit War Diary entries.", ephemeral=True)
			return
		changes = {key: value for key, value in {
			"opponent_clan_name": opponent, "match_date": match_date, "map_name": map_name, "midpoint_name": midpoint,
			"result": result, "match_type": match_type, "played_as": played_as, "stats_link": stats_link,
		}.items() if value is not None}
		if clear_stats_link:
			if stats_link is not None:
				await interaction.response.send_message("Choose a replacement stats link or clear it, not both.", ephemeral=True)
				return
			changes["stats_link"] = None
		if not changes:
			await interaction.response.send_message("Provide at least one field to correct.", ephemeral=True)
			return
		value = str(entry or interaction.channel_id)
		link = re.fullmatch(r"https://(?:www\.)?discord\.com/channels/(\d+)/(\d+)(?:/\d+)?/?", value)
		if link:
			if int(link.group(1)) != interaction.guild_id:
				await interaction.response.send_message("Choose a post in this Discord server.", ephemeral=True)
				return
			value = link.group(2)
		if not value.isdigit():
			await interaction.response.send_message("Provide a War Diary post link or thread ID.", ephemeral=True)
			return
		await interaction.response.defer(ephemeral=True, thinking=True)
		try:
			message = await self._edit_entry(interaction, int(value), changes)
		except ValueError as exc:
			message = str(exc)
		except (discord.HTTPException, OSError):
			log.exception("War Diary correction failed for %s", value)
			message = "Discord could not complete this correction. Check the bot's thread and message permissions."
		await interaction.followup.send(message, ephemeral=True)

	async def _send_diaryboard(
		self, period: date, board: dict, send: Callable[..., Awaitable[discord.Message]], *, page2: bool = True
	) -> discord.Message:
		"""Send an independent copy, leaving scheduled delivery tracking to the scheduler."""
		png = await asyncio.to_thread(render_poster, period, board)
		content = caption(period, board)
		if period == _utcnow().astimezone(DIARYBOARD_TIME.tzinfo).date().replace(day=1):
			content += "\nMonth in progress. These results are provisional."
		pages = [(png, "7DR War Diary")]
		if page2:
			try:
				ratings = await asyncio.to_thread(hll_ratings.standings, period)
				second = await asyncio.to_thread(render_ratings_poster, period, ratings)
				pages.append((second, "7DR global HLL Records awards"))
				if ratings["day"]:
					content += f"\nPage 2 · HLL Records standings on {ratings['day']}."
					if ratings["baseline"]:
						content += f" Gains use the first available rating from {ratings['baseline']}."
					else:
						content += " Gains need a second daily reading."
				else:
					content += "\nPage 2 · No HLL Records ratings were saved for this month."
			except Exception:
				log.exception("Could not prepare the ratings page for %s", period)
				content += "\nThe HLL Records page is temporarily unavailable."
		with ExitStack() as stack:
			files = []
			for index, (image, title) in enumerate(pages, 1):
				suffix = "" if index == 1 else "-page-2"
				attachment = discord.File(io.BytesIO(image), filename=f"7dr-diaryboard-{period:%Y-%m}{suffix}.png",
				                          description=f"{title} for {month_label(period)}, page {index}")
				files.append(stack.enter_context(closing(attachment)))
			return await send(content=content, files=files, allowed_mentions=discord.AllowedMentions.none())

	async def _publish_diaryboard(self, period: date) -> None:
		"""Only successful scheduled sends count towards monthly delivery."""
		async with self._diaryboard_lock:
			key = period.strftime("%Y-%m")
			issues = self._state.setdefault("diary_boards", {})
			previous = issues.get(key, {})
			if previous.get("final") and previous.get("channel_id") == DIARYBOARD_CHANNEL_ID:
				return
			board = self.get_kills_leaderboard(year=period.year, month=period.month)
			if not board["rows"]:
				return
			channel = self.bot.get_channel(DIARYBOARD_CHANNEL_ID) or await self.bot.fetch_channel(DIARYBOARD_CHANNEL_ID)
			if not isinstance(channel, (discord.TextChannel, discord.Thread)) or channel.guild.id != MAIN_GUILD_ID:
				raise RuntimeError("The War Diary poster channel is unavailable.")
			message = await self._send_diaryboard(period, board, channel.send)
			issues[key] = {"message_id": message.id, "channel_id": DIARYBOARD_CHANNEL_ID, "final": True}
			if not self._save_state():
				log.error("Posted %s diary board but could not save message ID %s", key, message.id)

	@tasks.loop(time=DIARYBOARD_TIME)
	async def post_monthly_diaryboard(self) -> None:
		# Check daily so a failed send or missing import can recover after the 1st.
		period = _due_diary_month(_utcnow())
		if period is None:
			return
		try:
			await self._publish_diaryboard(period)
		except Exception:
			log.exception("Could not publish the %s War Diary poster", month_label(period))

	@post_monthly_diaryboard.before_loop
	async def before_monthly_diaryboard(self) -> None:
		await self.bot.wait_until_ready()
		await self.post_monthly_diaryboard()  # Catch up after downtime.

	@app_commands.command(name="diaryboard", description="Post a copy of a monthly 7DR War Diary poster in this channel.")
	@app_commands.guilds(discord.Object(id=MAIN_GUILD_ID))
	@app_commands.describe(month="Choose a calendar month, for example Dec 2026.",
	                       page2="Include the HLL Records ratings page (default True).")
	async def diaryboard(self, interaction: discord.Interaction, month: str, page2: bool = True) -> None:
		today = _utcnow().astimezone(DIARYBOARD_TIME.tzinfo).date()
		try:
			period = parse_month(month)
			if period > today:
				raise ValueError("Choose this month or a previous month.")
		except ValueError as exc:
			await interaction.response.send_message(str(exc), ephemeral=True)
			return
		board = self.get_kills_leaderboard(year=period.year, month=period.month)
		if not board["rows"]:
			await interaction.response.send_message(
				f"No imported 7DR player stats for {month_label(period)}. Check the War Diary match links.",
				ephemeral=True,
			)
			return
		await interaction.response.defer(thinking=True)
		try:
			await self._send_diaryboard(period, board, interaction.followup.send, page2=page2)
			return
		except discord.HTTPException:
			log.exception("Discord rejected the War Diary poster")
			reply = "Could not publish the poster. Check the bot’s channel and file permissions."
		except (OSError, ValueError, RuntimeError):
			log.exception("Could not prepare the War Diary poster")
			reply = "Could not prepare the poster. Check the bot logs, poster artwork and fonts."
		await interaction.followup.send(reply)

	@diaryboard.autocomplete("month")
	async def diaryboard_months(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
		today = _utcnow().astimezone(DIARYBOARD_TIME.tzinfo).date()
		return [app_commands.Choice(name=label, value=label)
		        for label in month_options(self._get_match_records(), current, today)]

	async def _show_rating(self, interaction: discord.Interaction, user_id: int) -> None:
		await interaction.response.defer(ephemeral=True, thinking=True)
		try:
			row = await asyncio.to_thread(hll_ratings.member_rating, user_id)
		except Exception:
			log.exception("Could not read HLL Records member rating")
			await interaction.followup.send("Saved ratings are temporarily unavailable.", ephemeral=True)
			return
		if row is None:
			await interaction.followup.send("No saved rating for this member yet. Check their Basic Trained T17 link.", ephemeral=True)
			return
		embed = discord.Embed(title=discord.utils.escape_markdown(row["name"]), colour=0xA8AD73,
		                      description=f"HLL Records · {row['day']} · {row['status'].capitalize()} infantry rating")
		for key, title in (("hscore", "H-Score"), ("elo", "Infantry Kill ELO"), ("rank", "Global infantry rank"),
		                   ("hscore_gain", "Monthly H-Score"), ("elo_gain", "Monthly ELO"), ("rank_gain", "Places gained")):
			value = row[key]
			label = "—" if value is None else format(value, "+,.2f" if key.endswith("_gain") else ",.2f").rstrip("0").rstrip(".")
			embed.add_field(name=title, value=label)
		await interaction.followup.send(embed=embed, ephemeral=True)

	@app_commands.command(name="myrating", description="Show your latest saved HLL Records ratings privately.")
	@app_commands.guilds(discord.Object(id=MAIN_GUILD_ID))
	async def myrating(self, interaction: discord.Interaction) -> None:
		await self._show_rating(interaction, interaction.user.id)

	@app_commands.command(name="rating", description="Look up a 7DR member's latest HLL Records ratings.")
	@app_commands.guilds(discord.Object(id=MAIN_GUILD_ID))
	async def rating(self, interaction: discord.Interaction, player: discord.Member) -> None:
		await self._show_rating(interaction, player.id)

	@app_commands.command(name="wardiary_leaderboard", description="Show 7DR kills from linked War Diary match stats.")
	@app_commands.guild_only()
	async def wardiary_leaderboard(self, interaction: discord.Interaction, page: app_commands.Range[int, 1, 1000] = 1) -> None:
		board = self.get_kills_leaderboard()
		rows = board["rows"]
		pages = max(1, (len(rows) + 19) // 20)
		if page > pages:
			await interaction.response.send_message(f"Choose a page from 1 to {pages}.", ephemeral=True)
			return
		lines = [f"**{row['rank']}. {discord.utils.escape_markdown(row['name'])[:80]}** — {row['kills']:,} kills · {row['matches']} matches · K/D {row['kd'] if row['kd'] is not None else '—'}" for row in rows[(page - 1) * 20:page * 20]]
		embed = discord.Embed(title="War Diary — 7DR Kills", description="\n".join(lines) or "No 7DR player stats have been imported yet.", colour=discord.Colour.blurple())
		embed.set_footer(text=f"Page {page}/{pages} · {board['imported']}/{board['recorded']} matches imported · {board['missing_links']} missing links · {board['unsupported_links']} unsupported · {board['duplicate_links']} duplicates · {board['failed']} failed · {board['stale']} stale")
		await interaction.response.send_message(embed=embed, allowed_mentions=discord.AllowedMentions.none())

	@app_commands.command(
		name="wardiary_export",
		description="Download War Diary matches, midpoints, clan sides, and stats links as CSV.",
	)
	@app_commands.guild_only()
	async def wardiary_export(self, interaction: discord.Interaction) -> None:
		if not isinstance(interaction.user, discord.Member) or not _can_submit_member(interaction.user):
			await interaction.response.send_message(
				"You do not have permission to export War Diary results.",
				ephemeral=True,
			)
			return

		await interaction.response.defer(ephemeral=True, thinking=True)
		state_changed = False
		for record in self._get_match_records():
			if await self._hydrate_export_record(record):
				state_changed = True
			stats_link = str(record.get("stats_link") or "").strip()
			if stats_link:
				try:
					canonical_link = _canonical_stats_link(stats_link)
				except ValueError:
					canonical_link = None
				if canonical_link and canonical_link != stats_link:
					record["stats_link"] = canonical_link
					state_changed = True

		semaphore = asyncio.Semaphore(4)
		async def hydrate_sides(record: dict[str, Any]) -> bool:
			async with semaphore:
				return await self._hydrate_crcon_sides(record)

		side_results = await asyncio.gather(
			*(hydrate_sides(record) for record in self._get_match_records())
		)
		state_changed = state_changed or any(side_results)
		if state_changed:
			self._save_state()

		payload = self._build_export_csv()
		filename = f"wardiary_export_{_utcnow().date().isoformat()}.csv"
		await interaction.followup.send(
			content=f"Exported {len(self._get_match_records())} War Diary match(es).",
			file=discord.File(io.BytesIO(payload), filename=filename),
			ephemeral=True,
		)

	async def _build_event_review_transcript(self, thread: discord.Thread) -> tuple[bytes, int]:
		blocks: list[str] = []
		async for message in thread.history(limit=None, oldest_first=True):
			blocks.append(_transcript_message_block(message))
		header = (
			"EVENT REVIEW THREAD TRANSCRIPT\n"
			f"Thread: {thread.name} ({thread.id})\n"
			f"Generated: {_utcnow().strftime('%Y-%m-%d %H:%M:%S UTC')}\n"
			f"Messages: {len(blocks)}\n\n"
		)
		return (header + "\n\n---\n\n".join(blocks) + "\n").encode("utf-8"), len(blocks)

	@app_commands.command(
		name="transcript",
		description="Download a transcript of this War Diary event review thread.",
	)
	@app_commands.guild_only()
	async def transcript(self, interaction: discord.Interaction) -> None:
		thread = interaction.channel
		if not isinstance(thread, discord.Thread) or thread.parent_id != EVENT_REVIEW_CHANNEL_ID:
			await interaction.response.send_message(
				"Use `/transcript` inside a War Diary event review thread.",
				ephemeral=True,
			)
			return

		await interaction.response.defer(ephemeral=True, thinking=True)
		try:
			payload, message_count = await self._build_event_review_transcript(thread)
		except (discord.Forbidden, discord.HTTPException):
			log.exception("Failed reading event review thread %s for transcript", thread.id)
			await interaction.followup.send(
				"I could not read this thread's history. Please check my Read Message History permission.",
				ephemeral=True,
			)
			return

		upload_limit = interaction.guild.filesize_limit if interaction.guild else 8 * 1024 * 1024
		if len(payload) > max(0, upload_limit - TRANSCRIPT_SIZE_MARGIN):
			await interaction.followup.send(
				"This transcript is too large for the server's Discord upload limit.",
				ephemeral=True,
			)
			return

		await interaction.followup.send(
			content=f"Transcript generated with {message_count} message(s).",
			file=discord.File(io.BytesIO(payload), filename=_transcript_filename(thread.name)),
			ephemeral=True,
		)

	async def create_result_post(
		self,
		*,
		guild: discord.Guild,
		submitter: discord.Member,
		clan_name: str,
		opponent_clan_name: str,
		submitter_score: int,
		opponent_score: int,
		match_type: str,
		match_date: str,
		map_name: str,
		midpoint_name: str,
		stats_link: Optional[str],
		played_as: str,
	) -> tuple[Optional[discord.Thread], Optional[str]]:
		forum = await self._get_forum_channel()
		if forum is None:
			return None, "Failed to create the war diary post. Check the forum channel config."

		async with self._match_lock:
			existing_thread = await self._find_existing_match_thread(
				clan_name=clan_name,
				opponent_clan_name=opponent_clan_name,
				match_date=match_date,
			)
			if existing_thread is not None:
				return None, f"A match thread already exists for {opponent_clan_name} on {match_date}: {existing_thread.mention}"

			is_7dr_win = submitter_score > opponent_score
			next_win_count = self._count_recorded_7dr_wins() + 1 if is_7dr_win else self._count_recorded_7dr_wins()
			prefer_gif = is_7dr_win and GIF_WIN_INTERVAL > 0 and next_win_count % GIF_WIN_INTERVAL == 0

			thread_name = _truncate_thread_name(
				f"{clan_name} {submitter_score} - {opponent_score} {opponent_clan_name}"
			)
			image_bytes, output_extension = self._render_result_image(
				submitter_clan_name=clan_name,
				opponent_clan_name=opponent_clan_name,
				submitter_score=submitter_score,
				opponent_score=opponent_score,
				match_type=match_type,
				match_date=match_date,
				map_name=map_name,
				prefer_gif=prefer_gif,
			)
			filename = f"wardiary_{submitter_score}_{opponent_score}{output_extension}"
			file = discord.File(io.BytesIO(image_bytes), filename=filename)
			embed = self._build_result_embed(
				submitter_clan_name=clan_name,
				opponent_clan_name=opponent_clan_name,
				submitter_score=submitter_score,
				opponent_score=opponent_score,
				match_type=match_type,
				match_date=match_date,
				map_name=map_name,
				midpoint_name=midpoint_name,
				filename=filename,
				submitter=submitter,
				stats_link=stats_link,
				played_as=played_as,
			)

			content_lines: list[str] = []
			content_lines.append(f"Match type: {match_type}")
			content_lines.append(f"Match date: {match_date}")
			content_lines.append(f"Midpoint: {midpoint_name}")
			content_lines.append(f"Played as: {played_as}")
			content = "\n".join(content_lines) if content_lines else None
			applied_tags: list[discord.ForumTag] = []
			if map_name != OTHER_MAP_OPTION:
				map_tag = await self._get_or_create_forum_tag(forum, tag_name=map_name)
				if map_tag is not None:
					applied_tags.append(map_tag)

			try:
				created = await forum.create_thread(
					name=thread_name,
					content=content,
					embed=embed,
					file=file,
					applied_tags=applied_tags,
					allowed_mentions=discord.AllowedMentions.none(),
				)
			except Exception:
				log.exception("Failed creating war diary result post")
				return None, "Failed to create the war diary post. Check the forum channel config."

			thread, _message = self._extract_created_post(created)
			if thread is None:
				return None, "Failed to create the war diary post. Check the forum channel config."
			self._store_match_record(
				thread_id=thread.id,
				clan_name=clan_name,
				opponent_clan_name=opponent_clan_name,
				match_date=match_date,
				map_name=map_name,
				midpoint_name=midpoint_name,
				stats_link=stats_link,
				played_as=played_as,
				is_7dr_win=is_7dr_win,
				submitter_score=submitter_score,
				opponent_score=opponent_score,
				match_type=match_type,
			)
			self._save_state()
			return thread, None


async def setup(bot: commands.Bot):
	await bot.add_cog(WarDiaryCog(bot))
