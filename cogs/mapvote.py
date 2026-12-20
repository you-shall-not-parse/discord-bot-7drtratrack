import discord
from discord.ext import commands, tasks
from discord import app_commands
import asyncio
import os
import json
import random
import logging
from contextlib import asynccontextmanager
from dotenv import load_dotenv
from state_io import atomic_json_dump
from datetime import datetime, timezone, timedelta

from config import MAIN_GUILD_ID
from data_paths import data_path
from hll_API_backend import HLLBackendError, get_hll_backend_client

load_dotenv()

# --------------------------------------------------
# CONFIG YOU EDIT
# --------------------------------------------------

GUILD_ID = MAIN_GUILD_ID
MAPVOTE_CHANNEL_ID = 1583904480204693595
# Log destination can be a channel OR a thread
MAPVOTE_LOG_CHANNEL_ID = 1489697143227945121

# Role that can use /mapvote_* commands (plus admins)
MAPVOTE_ADMIN_ROLE_ID = 1279832920479109160  # set this to your role ID

# Vote ends this many seconds before match end
VOTE_END_OFFSET_SECONDS = 120

# Embed update speed
EMBED_UPDATE_INTERVAL = 10

GAMESTATE_FETCH_INTERVAL = 30

# Match event audit-log checks can run much slower than the embed redraw loop.
MATCH_LOG_CHECK_INTERVAL = 30

ROTATION_TO_NEXT_MAP_DELAY_SECONDS = 60

# How many map options to show
OPTIONS_PER_VOTE = 20

# Show voter nicknames alongside vote counts in the embed.
# Names are captured at vote-time (no extra API calls).
SHOW_VOTER_NAMES_IN_EMBED = True
MAX_VOTER_NAMES_PER_MAP = 8

# Delay the in-game "vote started" broadcast this many minutes into the match.
# This is sent once per match.
BROADCAST_START_DELAY_MINUTES = 1

# --------------------------------------------------
# IN-GAME BROADCASTS (CRCON message_all_players)
# Edit WHEN they send + their text here.
# --------------------------------------------------

# Each key below is used by code via send_broadcast("KEY", ...)
BROADCAST_SCHEDULE = {
    # Sent once per match, N minutes after Match Start (only while mapvote is enabled + vote is active)
    "START": {
        "enabled": True,
        "delay_minutes": BROADCAST_START_DELAY_MINUTES,
        "message": (
            "Vote for the next map on discord.gg/7dr!\n"
            "Choose your favourite from the voting menu!\n\n"
            "Join us now as a recruit or just join as a Blueberry to keep up to date with the latest news and map vote!"
        ),
    },
    # Sent once per match when vote has <= N seconds remaining
    "ENDING_SOON": {
        "enabled": True,
        "vote_remaining_seconds": 120,
        "message": (
            "Map vote closes in 2 minutes!\n\n"
            "Head over to discord.gg/7dr to cast your vote!\n\n"
            "Join us now as a recruit or just join as a Blueberry to keep up to date with the latest news and map vote!"
        ),
    },
    # Sent when vote ends and there were no votes
    "NO_VOTES": {
        "enabled": True,
        "message": (
            "No votes, the default map rotation wins.\n\n"
            "Head over to discord.gg/7dr to cast your vote!\n\n"
            "Join us now as a recruit or just join as a Blueberry to keep up to date with the latest news and map vote!"
        ),
    },
    # Sent when a single map wins the vote (no tie)
    "WINNER": {
        "enabled": True,
        "message": (
            "{winner} has won the vote!\n"
            "Head over to discord.gg/7dr to cast your vote on the next map!"
        ),
    },
    # Sent when there is a tie and we randomly select a winner
    "TIE": {
        "enabled": True,
        "message": "Tie detected! {winner} was randomly selected as the next map.",
    },
}

# Persistent state file (message id, enabled flag, etc.)
MAPVOTE_STATE_FILE = data_path("mapvote_state.json")

# Pretty name → CRCON ID
MAPS = {
    "Elsenborn Ridge Warfare (Dawn)": "elsenbornridge_warfare_morning",
    "Carentan Warfare": "carentan_warfare",
    "Foy Warfare": "foy_warfare",
    "Hill 400 Warfare": "hill400_warfare",
    "St. Marie Du Mont Warfare": "stmariedumont_warfare",
    "Juno Beach Warfare": "junobeach_warfare",
    "Utah Beach Warfare": "utahbeach_warfare",
    "St. Mere Eglise Warfare": "stmereeglise_warfare",
    "El Alamein Warfare": "elalamein_warfare",
    "Mortain Warfare (Dusk)": "mortain_warfare_dusk",
    "Driel Warfare": "driel_warfare",
    "Kursk Warfare": "kursk_warfare",
    "Hurtgen Forest Warfare": "hurtgenforest_warfare_V2",
    "Remagen Warfare": "remagen_warfare",
    "Omaha Beach Warfare": "omahabeach_warfare",
    "Kharkov Warfare": "kharkov_warfare",
    "Purple Heart Lane Warfare (Rain)": "PHL_L_1944_Warfare",
    "Tobruk Warfare (Dawn)": "tobruk_warfare_morning",
}

# Reverse lookup: CRCON map ID → pretty name
MAP_ID_TO_PRETTY = {mid: pretty for pretty, mid in MAPS.items()}

# Default rotation when mapvote is disabled
DEFAULT_ROTATION = [
    "stmariedumont_warfare",
    "stmereeglise_warfare",
    "hill400_warfare",
    "omahabeach_warfare",
    "remagen_warfare",
    "utahbeach_warfare",
]

# Full rotation template used when a voted winner is promoted to the front.
MAPVOTE_BASE_ROTATION = list(MAPS.values())

# Map images (put your real CDN URLs back in here)
MAP_CDN_IMAGES = {
    "Elsenborn Ridge Warfare (Dawn)": "https://cdn.discordapp.com/attachments/1098976074852999261/1444494673149300796/ChatGPT_Image_Nov_30_2025_01_05_17_AM.png?ex=69381ebf&is=6936cd3f&hm=cdb114a6a2550d2d83318d3b3c1d6717022fa0c8665c645818fb8c78b8f71fa3",
    "Carentan Warfare": "https://cdn.discordapp.com/attachments/1098976074852999261/1444515451727253544/file_00000000e5f871f488f94dd458b30c09.png?ex=69383219&is=6936e099&hm=40998a104cbffc2fe0b37c515f6158c9722606b7c1ec5d33bdc03e5eb4341e2a",
    "Foy Warfare": "https://cdn.discordapp.com/attachments/1098976074852999261/1444492145913499800/ChatGPT_Image_Nov_30_2025_12_55_43_AM.png?ex=69400564&is=693eb3e4&hm=b9c95afd2e8cb88158af73e707f8dbae744e4458be20369029dd92e8a8a467ab",
    "Hill 400 Warfare": "https://cdn.discordapp.com/attachments/1098976074852999261/1444497579210707004/ChatGPT_Image_Nov_30_2025_01_15_52_AM.png?ex=69382174&is=6936cff4&hm=f9e16ba8d2b9f20dd799bd5970c11f38c1f427689585e2d139cfd1294888a612",
    "St. Marie Du Mont Warfare": "https://cdn.discordapp.com/attachments/1098976074852999261/1444515451727253544/file_00000000e5f871f488f94dd458b30c09.png?ex=69383219&is=6936e099&hm=40998a104cbffc2fe0b37c515f6158c9722606b7c1ec5d33bdc03e5eb4341e2a",
    "Juno Beach Warfare": "https://cdn.discordapp.com/attachments/1098976074852999261/1512197512641904781/ChatGPT_Image_Jun_4_2026_09_52_06_PM.png?ex=6a23372e&is=6a21e5ae&hm=7670187d4fc6f2aa7a1266d02629cf185018407186d3556c1df59e62289d76b8",
    "Utah Beach Warfare": "https://cdn.discordapp.com/attachments/1098976074852999261/1449831598160740402/ChatGPT_Image_Dec_14_2025_06_32_36_PM.png?ex=69405465&is=693f02e5&hm=ec9dbcc1d930df308756a775714ce19d26bebf261a42f384d20af05dc0014004",
    "St. Mere Eglise Warfare": "https://cdn.discordapp.com/attachments/1098976074852999261/1447681599117463692/file_000000009b64720e96132fbd67f95f72.png?ex=6938820d&is=6937308d&hm=148aca7f2e9de99f00b1f2cb6c55660ae5ece263e62afa83fbece2f9193610ef",
    "El Alamein Warfare": "https://cdn.discordapp.com/attachments/1098976074852999261/1448462224795373588/file_00000000627c71f4bbc1994fb582be8c.png?ex=693ff651&is=693ea4d1&hm=e6096c26fb8a2c74e9347ebd8477d3b5956521829486e7b192e18f92cffe8830",
    "Mortain Warfare (Dusk)": "https://cdn.discordapp.com/attachments/1098976074852999261/1448462040632004802/76807A80-FA7B-4965-9A21-0798CEA11042.png?ex=693ff625&is=693ea4a5&hm=3a05171a2a203ba1487a324a893829466e68342cebd2659215d53ab9bc93f4b4",
    "Smolensk Warfare (Dusk)": "https://cdn.discordapp.com/attachments/1098976074852999261/1449390736989491363/file_0000000022f071f4a9771a3645023ed5.png?ex=69400b50&is=693eb9d0&hm=5d2d3dffc888d136aacd11c3525e1e3070907f147277785651ef3c79ee2dae7f&",
    "Driel Warfare": "https://cdn.discordapp.com/attachments/1098976074852999261/1444671257730744360/file_00000000d254720eb1ce02f6506ae926.png?ex=69381a74&is=6936c8f4&hm=e2772de15b5aa855d3abad443e614d5b2280f7a4f529aaf759f515c70d3ca7cc&",
    "Kursk Warfare": "https://cdn.discordapp.com/attachments/1098976074852999261/1449501011214598214/Screenshot_20251213_221442_Discord.jpg?ex=693fc943&is=693e77c3&hm=a80dc5533d1f73573ea6d3b0bb1adfa1f51cbd936d81a3fefd5535a1fd3dce67",
    "Carentan Warfare (Night)": "https://cdn.discordapp.com/attachments/1098976074852999261/1449390736410939574/file_0000000083ec72468f8a73042c9f9913.png?ex=69400b4f&is=693eb9cf&hm=48754f26b1b1d209ac351b795e906663f0e9c09d2cd21f6e470d8f72970b9005&",
    "Hurtgen Forest Warfare": "https://cdn.discordapp.com/attachments/1098976074852999261/1444676650653450411/file_000000005384720e8f124201b4e379a9.png?ex=69381f7a&is=6936cdfa&hm=e2d5ea8302bfd2744a5be5a199388945c8eb60218216aae29a5b2ea71aa1e302",
    "Remagen Warfare": "https://cdn.discordapp.com/attachments/1098976074852999261/1449390736003960889/file_00000000aa3071f492f35b0111fed5e2.png?ex=69400b4f&is=693eb9cf&hm=d776d5f87f3d73a1b1fdcb782c3204a29a055677368edfbc1aac18e04f53bc94&",
    "Omaha Beach Warfare": "https://cdn.discordapp.com/attachments/1098976074852999261/1448106330052362301/ChatGPT_Image_Dec_10_2025_12_16_56_AM.png?ex=693a0d9d&is=6938bc1d&hm=6614c98b63a7c58eaea7638a718ef854e5c074796001808cb6faf0557b46ea2a",
    "Kharkov Warfare": "https://cdn.discordapp.com/attachments/1098976074852999261/1444687960845979780/file_0000000068b47208b053f27323047cda.png?ex=69382a02&is=6936d882&hm=5c7745f15e886825b5b26d3ed4b18a33808332cd2dbedc71e5dba0f8bd9bda8c&",
    "Purple Heart Lane Warfare (Rain)": "https://cdn.discordapp.com/attachments/1098976074852999261/1442258185137295380/file_000000009ba871f4b7700cb80af3a3f3.png?ex=6937e4db&is=6936935b&hm=ffcf7d5e580476b6af6f2c5a1a1055ed656aa86034c14094d9434b0d2019f8cc&g",
    "Tobruk Warfare (Dawn)": "https://cdn.discordapp.com/attachments/1098976074852999261/1449390737593602259/file_00000000735871f4bb2cbbbced7ffbf7.png?ex=69400b50&is=693eb9d0&hm=5ec261995e8bb89a059a686f41ef8da731a5cbdd44dddb4bc356ddec9f368309&",
    "Stalingrad Warfare": "https://cdn.discordapp.com/attachments/1098976074852999261/1449396751206191364/file_00000000d4c871f4ac3d6d200f6a92ca_1.png?ex=694010e9&is=693ebf69&hm=1a90a0b6c9af30b6d400cc70d89d36ad778d88fb759d125abffc669b8511acf2&",
}

STANDBY_CDN_IMAGE = "https://cdn.discordapp.com/attachments/1098976074852999261/1448099075143503922/file_0000000040dc7208b0cf42742a355373.png?ex=6959021b&is=6957b09b&hm=99dbef9dafb5f6212c555986c6c8db96d1d006e430270adc383e601b6fee710d"
OFFLINE_CDN_IMAGE = "https://cdn.discordapp.com/attachments/1098976074852999261/1444486531531280505/ChatGPT_Image_Nov_30_2025_12_33_09_AM.png?ex=6938172a&is=6936c5aa&hm=b08120d9cf51a7bf212e0926cb12036c429d6287a7b542fc8f4bc3b1aac36017"
DISABLED_CDN_IMAGE = "https://cdn.discordapp.com/attachments/1098976074852999261/1444486531531280505/ChatGPT_Image_Nov_30_2025_12_33_09_AM.png?ex=6938172a&is=6936c5aa&hm=b08120d9cf51a7bf212e0926cb12036c429d6287a7b542fc8f4bc3b1aac36017"

# Back-compat: older constants removed in favor of BROADCAST_SCHEDULE above.

MAPVOTE_LOGGER = logging.getLogger("MapVote")
MAPVOTE_LAST_GAMESTATE_ERROR: str | None = None


def _get_mapvote_backend():
    return get_hll_backend_client()


def _set_last_gamestate_error(message: str | None) -> None:
    global MAPVOTE_LAST_GAMESTATE_ERROR
    cleaned = str(message or "").strip()
    MAPVOTE_LAST_GAMESTATE_ERROR = cleaned or None


async def rcon_set_rotation(map_ids: list[str]):
    try:
        return await _get_mapvote_backend().set_mapvote_rotation(map_ids)
    except HLLBackendError as e:
        print(f"[MapVote] set rotation failed: {e}")
        return {"error": str(e), "failed": True}


async def rcon_set_next_map(map_id: str):
    try:
        return await _get_mapvote_backend().set_mapvote_next_map(map_id)
    except HLLBackendError as e:
        print(f"[MapVote] set next map failed: {e}")
        return {"error": str(e), "failed": True}


async def rcon_get_recent_logs(filter_actions: list[str], limit: int = 100):
    try:
        logs = await _get_mapvote_backend().get_mapvote_logs()
    except HLLBackendError as e:
        print(f"[MapVote] recent logs failed: {e}")
        return {"error": str(e), "failed": True}

    selected_actions = {str(action or "").strip().upper() for action in filter_actions}
    filtered_logs = [
        log for log in logs
        if any(
            selected_action in str(log.get("action") or "").strip().upper()
            for selected_action in selected_actions
        )
    ]
    filtered_logs.sort(key=lambda item: item.get("timestamp_ms") or item.get("id") or 0)
    if limit > 0:
        filtered_logs = filtered_logs[-limit:]
    return {"result": {"logs": filtered_logs}}


# --------------------------------------------------
# HELPERS
# --------------------------------------------------

def fmt_vote_secs(sec):
    if sec is None:
        return "Unknown"
    sec = max(0, int(sec))
    m = sec // 60
    s = sec % 60
    return f"{m:02d}:{s:02d}"


def build_rotation_with_winner(winner_id: str) -> list[str]:
    winner = str(winner_id or "").strip()
    if not winner:
        return list(MAPVOTE_BASE_ROTATION)

    ordered = [winner]
    ordered.extend(map_id for map_id in MAPVOTE_BASE_ROTATION if map_id != winner)
    return ordered


def load_persistent_state() -> dict:
    if not os.path.exists(MAPVOTE_STATE_FILE):
        return {}
    try:
        with open(MAPVOTE_STATE_FILE, "r") as f:
            return json.load(f)
    except Exception as e:
        print("[MapVote] Failed to load state file:", e)
        return {}


def save_persistent_state(data: dict):
    try:
        atomic_json_dump(MAPVOTE_STATE_FILE, data, indent=4)
    except Exception as e:
        print("[MapVote] Failed to save state file:", e)


async def fetch_gamestate():
    try:
        data = await _get_mapvote_backend().get_mapvote_game_state()
    except HLLBackendError as e:
        _set_last_gamestate_error(str(e))
        MAPVOTE_LOGGER.warning("Mapvote gamestate read failed: %s", e)
        return None

    if not data:
        _set_last_gamestate_error("empty response from HLL backend")
        MAPVOTE_LOGGER.warning("Mapvote gamestate read failed: empty response")
        return None

    res = data
    cur = res.get("current_map", {})

    try:
        parsed = {
            "current_map_id": cur.get("id"),
            "current_map_pretty": cur.get("pretty_name"),
            "current_image_name": cur.get("image_name"),
            "time_remaining": float(res.get("time_remaining", 0)),
            "raw_time_remaining": res.get("raw_time_remaining", "0:00:00"),
            "axis_players": int(res.get("num_axis_players", 0)),
            "allied_players": int(res.get("num_allied_players", 0)),
            "axis_score": int(res.get("axis_score", 0)),
            "allied_score": int(res.get("allied_score", 0)),
            "server_name": res.get("server_name", "Unknown server"),
        }
        _set_last_gamestate_error(None)
        return parsed
    except Exception as e:
        _set_last_gamestate_error(f"Gamestate parse error: {e}")
        MAPVOTE_LOGGER.warning("Mapvote gamestate parse failed: %s | payload=%r", e, data)
        return None


def classify_status(gs: dict | None, enabled: bool) -> str:
    """
    Returns one of: "OFFLINE", "DISABLED", "STANDBY", "ACTIVE"
    """
    if gs is None:
        return "OFFLINE"

    if not enabled:
        return "DISABLED"

    total_players = gs["axis_players"] + gs["allied_players"]
    time_remaining = gs["time_remaining"]

    # Standby: no players, timer not running
    if total_players == 0 and time_remaining == 0:
        return "STANDBY"

    return "ACTIVE"


def mapvote_staff_check():
    async def predicate(interaction: discord.Interaction) -> bool:
        if not isinstance(interaction.user, discord.Member):
            return False
        if interaction.user.guild_permissions.administrator:
            return True
        role = interaction.guild.get_role(MAPVOTE_ADMIN_ROLE_ID)
        return role is not None and role in interaction.user.roles

    return app_commands.check(predicate)


# --------------------------------------------------
# VOTE STATE
# --------------------------------------------------

class VoteState:
    def __init__(self):
        self.active: bool = False
        self.vote_channel: discord.TextChannel | None = None
        self.vote_message_id: int | None = None

        self.match_map_id: str | None = None
        self.match_map_pretty: str | None = None
        self.vote_start_at: datetime | None = None
        self.vote_end_at: datetime | None = None
        self.warning_sent: bool = False

        self.options: dict[str, str] = {}       # pretty → map_id
        self.user_votes: dict[int, str] = {}    # user_id → map_id
        self.user_display_names: dict[int, str] = {}  # user_id → display name
        self.vote_counts: dict[str, int] = {}   # map_id → int

    def reset_for_match(self, gs: dict):
        self.active = True
        self.vote_message_id = None

        self.match_map_id = gs["current_map_id"]
        self.match_map_pretty = gs["current_map_pretty"]

        now = datetime.now(timezone.utc)
        tr = float(gs["time_remaining"] or 0.0)

        # Vote closes VOTE_END_OFFSET_SECONDS before match end.
        end_in = max(0, tr - VOTE_END_OFFSET_SECONDS)

        self.vote_start_at = now
        self.vote_end_at = now + timedelta(seconds=end_in)
        self.warning_sent = False

        self.user_votes.clear()
        self.user_display_names.clear()
        self.vote_counts.clear()

    def set_options(self, mapping: dict[str, str]):
        self.options = mapping

    def record_vote(self, user_id: int, map_id: str, display_name: str | None = None):
        old = self.user_votes.get(user_id)
        if old == map_id:
            return

        if display_name:
            self.user_display_names[user_id] = display_name

        # remove old vote
        if old:
            self.vote_counts[old] = max(0, self.vote_counts.get(old, 1) - 1)
            if self.vote_counts[old] == 0:
                self.vote_counts.pop(old, None)

        # add new vote
        self.user_votes[user_id] = map_id
        self.vote_counts[map_id] = self.vote_counts.get(map_id, 0) + 1

    def winner(self):
        if not self.vote_counts:
            return None
        return max(self.vote_counts, key=self.vote_counts.get)

    def winners_tied(self) -> list[str]:
        """Return all map_ids tied for the highest vote count."""
        if not self.vote_counts:
            return []
        top = max(self.vote_counts.values())
        return [mid for mid, cnt in self.vote_counts.items() if cnt == top]


# --------------------------------------------------
# UI
# --------------------------------------------------

class MapVoteSelect(discord.ui.Select):
    def __init__(self, vote_state: VoteState, cog_ref: "MapVote"):
        self.state = vote_state
        self.cog = cog_ref

        options = [
            discord.SelectOption(label=pretty, value=map_id)
            for pretty, map_id in vote_state.options.items()
        ]

        super().__init__(
            placeholder="Vote for the next map…",
            min_values=1,
            max_values=1,
            options=options
        )

    async def callback(self, interaction: discord.Interaction):
        if not self.state.active:
            return await interaction.response.send_message(
                "Voting is not currently active.",
                ephemeral=True
            )

        map_id = self.values[0]
        if map_id not in self.state.options.values():
            return await interaction.response.send_message("Please use the current vote menu.", ephemeral=True)
        display_name = None
        if isinstance(interaction.user, discord.Member):
            display_name = interaction.user.display_name
        self.state.record_vote(interaction.user.id, map_id, display_name=display_name)

        await interaction.response.send_message(
            "Your vote has been recorded.",
            ephemeral=True
        )

        # Refresh the live embed without forcing a new backend read.
        await self.cog.refresh_active_embed(force=False)


class MapVoteView(discord.ui.View):
    def __init__(self, state: VoteState, cog: "MapVote"):
        super().__init__(timeout=None)
        self.add_item(MapVoteSelect(state, cog))


# --------------------------------------------------
# COG
# --------------------------------------------------

class MapVote(commands.Cog, name="[API] MapVote"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.state = VoteState()

        # Persisted data
        persisted = load_persistent_state()
        # Activate once on migration. Respect later staff disables across restarts.
        same_channel = persisted.get("channel_id") == MAPVOTE_CHANNEL_ID
        self.saved_message_id = persisted.get("message_id") if same_channel else None
        self.saved_channel_id = MAPVOTE_CHANNEL_ID
        self.mapvote_enabled = persisted.get("mapvote_enabled", True) if same_channel else True
        self._vote_lock = asyncio.Lock()
        self._requested_map = persisted.get("requested_map") if same_channel else None
        # Only the request cog knows whether an unfinished approval is still
        # waiting for players or was returned to staff on restart.
        requests = bot.get_cog("EventMapRequests")
        waiting = requests.waiting_map_target() if requests else None
        if isinstance(waiting, str) and waiting:
            self._requested_map = {"target": waiting}
        elif self._requested_map and not self._requested_map.get("command_ms"):
            self._requested_map = None
        self.last_processed_log_id: int | None = persisted.get("last_processed_log_id")
        # If previously stored small incremental IDs, reset to None so we don't skip timestamp_ms logs
        if self.last_processed_log_id and self.last_processed_log_id < 10_000_000_000:
            self.last_processed_log_id = None

        # Embed-only notices (replaces standalone Discord messages)
        self._embed_vote_notice: str | None = None
        self._embed_last_result: str | None = None

        # UI view
        self.vote_view: MapVoteView | None = None
        # Serialize edits to prevent races that can trigger reposts
        self._embed_lock = asyncio.Lock()
        # Cooldown to avoid immediate re-posts if Discord returns stale fetch
        self._last_create_ts: float | None = None
        self._last_gamestate: dict | None = None
        self._last_gamestate_ts: float = 0.0
        self._last_match_log_check_ts: float = 0.0

        # Delayed BROADCAST_START (send once per match)
        self._broadcast_start_task: asyncio.Task | None = None
        self._broadcast_start_scheduled_for_match_id: int | None = None
        self._broadcast_start_sent_for_match_id: int | None = None
        self._set_next_map_task: asyncio.Task | None = None

    async def get_cached_gamestate(self, *, force: bool = False) -> dict | None:
        now_ts = asyncio.get_running_loop().time()
        if not force and (now_ts - self._last_gamestate_ts) < GAMESTATE_FETCH_INTERVAL:
            return self._last_gamestate

        gs = await fetch_gamestate()
        self._last_gamestate = gs
        self._last_gamestate_ts = now_ts
        return gs

    async def _fast_forward_match_log_cursor(self):
        """Advance last_processed_log_id to the newest match log entry.

        This prevents replaying a backlog of Match Start/Ended logs after the
        bot has been disabled/offline for a while.
        """
        logs_data = await rcon_get_recent_logs(["Match Start", "Match Ended", "Match"], limit=1)
        if not logs_data or logs_data.get("error") or logs_data.get("failed"):
            return

        logs = logs_data.get("result", {}).get("logs", []) or []
        if not logs:
            return

        latest_id = 0
        for log in logs:
            log_id = log.get("timestamp_ms") or log.get("id") or 0
            if isinstance(log_id, (int, float)) and log_id > latest_id:
                latest_id = int(log_id)

        if latest_id and (self.last_processed_log_id is None or latest_id > self.last_processed_log_id):
            self.last_processed_log_id = latest_id
            self._save_state_file()

    # ---------------- Persistence helpers ----------------

    def _save_state_file(self):
        data = {
            "message_id": self.saved_message_id,
            "channel_id": self.saved_channel_id,
            "mapvote_enabled": self.mapvote_enabled,
            "last_processed_log_id": self.last_processed_log_id,
            "requested_map": self._requested_map,
        }
        save_persistent_state(data)

    @asynccontextmanager
    async def approved_map_request(self, target: str):
        """Serialize CRCON rotation writes with staff-approved map and layout changes."""
        # Signal priority before waiting for a poll that may already be
        # fetching match-end logs. An in-flight rotation must finish first.
        self._requested_map = {"target": target}
        self.state.active = False
        self._cancel_task("_broadcast_start_task", extra_reset_attrs=["_broadcast_start_scheduled_for_match_id"])
        self._cancel_task("_set_next_map_task")
        try:
            async with self._vote_lock:
                previous = self.state
                self.state = VoteState()
                self.state.match_map_id = previous.match_map_id
                if self.vote_view:
                    self.vote_view.stop()
                    self.vote_view = None
                self._embed_vote_notice = self._embed_last_result = None
                self._save_state_file()
                await self.ensure_embed("REQUEST", self._last_gamestate)
                yield
        except (Exception, asyncio.CancelledError):
            # The map may already have flipped before a layout failure.
            # Re-read CRCON before opening a fresh ballot.
            self._requested_map = None
            self.state.match_map_id = None
            self._save_state_file()
            raise
        finally:
            self._last_gamestate_ts = 0

    def expect_map_load(self, *, restart: bool = False):
        # A layout restarts the same layer. Its first load during the 90-second
        # wait must never count as the start of the requested layout.
        current = (self._last_gamestate or {}).get("current_map_id") or self.state.match_map_id
        self._requested_map.update(
            command_ms=int(datetime.now(timezone.utc).timestamp()) * 1000,
            require_start=restart or current == self._requested_map["target"],
        )
        self._save_state_file()

    async def _resume_requested_map(self, gs):
        request = self._requested_map
        command_ms = request.get("command_ms")
        if not command_ms or not gs or not gs.get("current_map_id"):
            return
        if gs.get("time_remaining", 0) <= VOTE_END_OFFSET_SECONDS:
            return
        if gs["current_map_id"] != request["target"]:
            # A restart may have missed the entire requested round. Only a
            # subsequent match start can release an obsolete request.
            started = await self._get_latest_match_start_id()
            if not started or started < command_ms + 300_000:
                return
        elif request["require_start"]:
            started = await self._get_latest_match_start_id()
            if not started or started < command_ms:
                return
        # Ignore MATCH ENDED from the cancelled round, including delayed logs.
        confirmed_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        await self._fast_forward_match_log_cursor()
        if self._requested_map is not request:
            return
        self.last_processed_log_id = max(self.last_processed_log_id or 0, confirmed_ms)
        self._requested_map = None
        self._save_state_file()
        if self.mapvote_enabled:
            await self.start_vote(gs)

    # ---------------- Lifecycle ----------------

    def cog_unload(self):
        if self.tick_task.is_running():
            self.tick_task.cancel()

        self._cancel_task("_broadcast_start_task", extra_reset_attrs=["_broadcast_start_scheduled_for_match_id"])
        self._cancel_task("_set_next_map_task")

    def _cancel_task(self, task_attr: str, *, extra_reset_attrs: list[str] | None = None):
        task = getattr(self, task_attr, None)
        if task and not task.done():
            task.cancel()
        setattr(self, task_attr, None)
        for attr in extra_reset_attrs or []:
            setattr(self, attr, None)

    async def _get_latest_match_start_id(self) -> int | None:
        """Return timestamp_ms/id of the latest Match Start log entry."""
        logs_data = await rcon_get_recent_logs(["Match Start"], limit=1)
        if not logs_data or logs_data.get("error") or logs_data.get("failed"):
            return None
        logs = logs_data.get("result", {}).get("logs", []) or []
        if not logs:
            return None
        log = logs[-1]
        log_id = log.get("timestamp_ms") or log.get("id")
        try:
            return int(log_id)
        except Exception:
            return None

    async def _schedule_broadcast_start(self):
        """Schedule BROADCAST_START for X minutes after match start."""
        cfg = BROADCAST_SCHEDULE.get("START", {})
        if not cfg.get("enabled", True):
            return

        state = self.state
        match_id = await self._get_latest_match_start_id()
        if state is not self.state or not state.active:
            return

        # If we can't identify the match, just schedule from "now" as best-effort.
        if not match_id:
            self._cancel_task("_broadcast_start_task", extra_reset_attrs=["_broadcast_start_scheduled_for_match_id"])
            delay_minutes = float(cfg.get("delay_minutes", BROADCAST_START_DELAY_MINUTES) or 0)
            delay_seconds = max(0, int(delay_minutes * 60))
            print(f"[MapVote] Scheduling START broadcast in {delay_seconds}s (match id unknown)")
            self._broadcast_start_scheduled_for_match_id = None
            self._broadcast_start_task = asyncio.create_task(
                self._broadcast_after_delay(
                    key="START",
                    match_id=None,
                    delay_seconds=float(delay_seconds),
                    require_vote_active=True,
                    sent_attr="_broadcast_start_sent_for_match_id",
                    fmt_kwargs={},
                )
            )
            return

        if self._broadcast_start_sent_for_match_id == match_id:
            return
        if (
            self._broadcast_start_scheduled_for_match_id == match_id
            and self._broadcast_start_task
            and not self._broadcast_start_task.done()
        ):
            return

        self._cancel_task("_broadcast_start_task", extra_reset_attrs=["_broadcast_start_scheduled_for_match_id"])

        delay_minutes = float(cfg.get("delay_minutes", BROADCAST_START_DELAY_MINUTES) or 0)
        delay_sec = max(0, int(delay_minutes * 60))
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        elapsed_sec = max(0.0, (now_ms - match_id) / 1000.0)
        remaining = max(0.0, delay_sec - elapsed_sec)

        self._broadcast_start_scheduled_for_match_id = match_id
        print(f"[MapVote] Scheduling START broadcast in {int(remaining)}s for match {match_id}")
        self._broadcast_start_task = asyncio.create_task(
            self._broadcast_after_delay(
                key="START",
                match_id=match_id,
                delay_seconds=float(remaining),
                require_vote_active=True,
                sent_attr="_broadcast_start_sent_for_match_id",
                fmt_kwargs={},
            )
        )

    async def _broadcast_after_delay(
        self,
        *,
        key: str,
        match_id: int | None,
        delay_seconds: float,
        require_vote_active: bool,
        sent_attr: str,
        fmt_kwargs: dict,
    ):
        """Sleep, validate match, dedupe, then send a scheduled broadcast."""
        try:
            if delay_seconds > 0:
                await asyncio.sleep(delay_seconds)

            # Ensure we're still in the same match (if match_id is known)
            if match_id is not None:
                current_match_id = await self._get_latest_match_start_id()
                # If we can't read logs right now, don't abort the broadcast.
                # We'll send best-effort rather than silently skipping.
                if current_match_id is not None and current_match_id != match_id:
                    print(f"[MapVote] {key} broadcast skipped (match changed: {match_id} -> {current_match_id})")
                    return

                already_sent = getattr(self, sent_attr, None)
                if already_sent == match_id:
                    return

            # Only send while enabled; optionally require vote active (START)
            if not self.mapvote_enabled:
                print(f"[MapVote] {key} broadcast skipped (mapvote disabled)")
                return
            if require_vote_active and not self.state.active:
                print(f"[MapVote] {key} broadcast skipped (vote not active)")
                return

            print(f"[MapVote] Sending broadcast: {key}")
            await self.send_broadcast(key, **(fmt_kwargs or {}))
            if match_id is not None:
                setattr(self, sent_attr, match_id)
        except asyncio.CancelledError:
            return
        except Exception as e:
            print(f"[MapVote] {key} broadcast task error: {e}")

    async def _set_next_map_after_delay(
        self,
        *,
        winner_id: str,
        pretty_name: str,
        log_channel: discord.abc.Messageable,
    ):
        try:
            await asyncio.sleep(ROTATION_TO_NEXT_MAP_DELAY_SECONDS)
            res = await rcon_set_next_map(winner_id)
            await log_channel.send(f"Backend response (next map after rotation delay):\n```{res}```")
            if isinstance(res, dict) and res.get("failed"):
                MAPVOTE_LOGGER.warning("Next map check failed: %s", res.get("error"))
                return
            print(f"[MapVote] Next map confirmed: {pretty_name}")
        except asyncio.CancelledError:
            return
        except Exception as e:
            print(f"[MapVote] set next map delayed task error: {e}")

    def _schedule_set_next_map(
        self,
        *,
        winner_id: str,
        pretty_name: str,
        log_channel: discord.abc.Messageable,
    ):
        self._cancel_task("_set_next_map_task")
        if self._requested_map or not self.mapvote_enabled:
            return
        self._set_next_map_task = asyncio.create_task(
            self._set_next_map_after_delay(
                winner_id=winner_id,
                pretty_name=pretty_name,
                log_channel=log_channel,
            )
        )

    @commands.Cog.listener()
    async def on_ready(self):
        if self.tick_task.is_running():
            return
        # Refresh only our own panel in the configured channel.
        try:
            if self.saved_channel_id and self.saved_message_id:
                channel = self.bot.get_channel(self.saved_channel_id)
                if isinstance(channel, discord.TextChannel):
                    try:
                        old_msg = await channel.fetch_message(self.saved_message_id)
                        if old_msg.author.id == self.bot.user.id:
                            await old_msg.delete()
                    except discord.NotFound:
                        pass
                    except Exception as e:
                        print(f"[MapVote] Failed to delete old embed: {e}")
            # Clear saved IDs so a fresh message is created
            self.saved_message_id = None
            self.saved_channel_id = MAPVOTE_CHANNEL_ID
            self._save_state_file()
        except Exception as e:
            print(f"[MapVote] Error while clearing old embed: {e}")

        # Ensure initial embed exists in some state (fresh)
        await self.ensure_initial_embed()

        # Prevent replaying a backlog of match logs after downtime.
        # We'll derive the current state from gamestate instead.
        try:
            await self._fast_forward_match_log_cursor()
        except Exception as e:
            print(f"[MapVote] Failed to fast-forward match log cursor: {e}")

        # Force-start vote if match is active and no vote running after a restart
        try:
            gs = await self.get_cached_gamestate(force=True)
            if gs and self.mapvote_enabled:
                status = classify_status(gs, self.mapvote_enabled)
                if status == "ACTIVE" and not self.state.active and gs.get("time_remaining", 0) > VOTE_END_OFFSET_SECONDS:
                    await self.start_vote(gs)
        except Exception as e:
            print(f"[MapVote] on_ready auto-start error: {e}")

        # Start background task once
        if not self.tick_task.is_running():
            self.tick_task.start()
            print("[MapVote] tick_task started")
            
    # --------------------------------------------------
    # Broadcast using message_all_players
    # --------------------------------------------------
    async def message_all_players(self, message: str):
        if not message:
            return

        try:
            resp = await _get_mapvote_backend().send_mapvote_message_to_all(message)
        except HLLBackendError as e:
            print(f"[MapVote] message_all_players failed: {e}")
            return

        if not resp or (isinstance(resp, dict) and (resp.get("error") or resp.get("failed") or resp.get("success") is False)):
            print("[MapVote] message_all_players failed:", resp)

    async def send_broadcast(self, key: str, **fmt_kwargs):
        if self._requested_map or not self.mapvote_enabled:
            return
        cfg = BROADCAST_SCHEDULE.get(key)
        if not cfg:
            print(f"[MapVote] Unknown broadcast key: {key}")
            return
        if not cfg.get("enabled", True):
            return

        msg = cfg.get("message", "")
        if fmt_kwargs:
            try:
                msg = msg.format(**fmt_kwargs)
            except Exception as e:
                print(f"[MapVote] Failed to format broadcast '{key}': {e}")
                return

        await self.message_all_players(msg)

    # --------------------------------------------------
    # Slash commands
    # --------------------------------------------------

    @app_commands.command(
        name="mapvote_enable",
        description="Enable map voting (starts immediately if a match is active)."
    )
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    @mapvote_staff_check()
    async def mapvote_enable_cmd(self, interaction: discord.Interaction):
        # If already enabled, still force-start vote if a match is active and no vote running
        await interaction.response.send_message("Enabling map voting…", ephemeral=True)

        if self._requested_map:
            self.mapvote_enabled = True
            self._save_state_file()
            await interaction.followup.send("Voting will resume when the approved map loads.", ephemeral=True)
            return

        # Do NOT replay historical match logs when coming back online.
        # Fast-forward the cursor first, then enable voting.
        await self._fast_forward_match_log_cursor()

        self.mapvote_enabled = True
        self._save_state_file()

        gs = await fetch_gamestate()
        if gs:
            status = classify_status(gs, self.mapvote_enabled)
            if status == "ACTIVE" and gs.get("time_remaining", 0) > VOTE_END_OFFSET_SECONDS:
                if not self.state.active:
                    await self.start_vote(gs)
                    await interaction.followup.send(
                        "✅ Map voting enabled and vote started for the current match.",
                        ephemeral=True
                    )
                    return
                else:
                    await interaction.followup.send(
                        "✅ Map voting enabled. A vote is already active.",
                        ephemeral=True
                    )
                    return

        await interaction.followup.send(
            "✅ Map voting enabled. It will start automatically when the next match begins.",
            ephemeral=True
        )
        await self.refresh_status_embed()

    @app_commands.command(
        name="mapvote_disable",
        description="Disable map voting and restore default map rotation."
    )
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    @mapvote_staff_check()
    async def mapvote_disable_cmd(self, interaction: discord.Interaction):
        if not self.mapvote_enabled:
            return await interaction.response.send_message(
                "⚠️ Map voting is already disabled.",
                ephemeral=True
            )
        
        self.mapvote_enabled = False
        self._cancel_task("_broadcast_start_task", extra_reset_attrs=["_broadcast_start_scheduled_for_match_id"])
        self.state.active = False
        self.state.warning_sent = False
        self._save_state_file()

        await interaction.response.defer(ephemeral=True)
        notice = "Voting disabled. The approved map request keeps priority."
        if not self._requested_map:
            async with self._vote_lock:
                if not self._requested_map:
                    result = await rcon_set_rotation(DEFAULT_ROTATION)
                    notice = ("Voting disabled. The default rotation could not be restored."
                              if not result or result.get("failed")
                              else "Voting disabled. The default rotation has been restored.")
        await interaction.followup.send(notice, ephemeral=True)
        await self.refresh_status_embed()

    # --------------------------------------------------
    # Embed & status handling
    # --------------------------------------------------

    def build_embed(self, status: str, gs: dict | None) -> discord.Embed:
        now = datetime.now(timezone.utc)

        # Extract gamestate values with defaults
        gs_ = gs or {}
        current = gs_.get("current_map_pretty", "Unknown")
        raw_time = gs_.get("raw_time_remaining", "0:00:00")
        axis = gs_.get("axis_players", 0)
        allied = gs_.get("allied_players", 0)
        axis_score = gs_.get("axis_score", 0)
        allied_score = gs_.get("allied_score", 0)
        server_name = gs_.get("server_name", "Unknown server")

        # Base embed
        embed = discord.Embed(
            title="🗺️ 7DR Map Voting",
            color=discord.Color.red(),
            timestamp=now
        )
        embed.set_footer(text=server_name)

        # Status-specific description + image
        if status == "REQUEST":
            target = self._requested_map["target"]
            pretty = MAP_ID_TO_PRETTY.get(target, target)
            embed.description = (
                f"Staff approved **{pretty}**. The previous vote has been cancelled.\n\n"
                "A fresh vote will open when the requested map and layout are ready."
            )
        elif status == "OFFLINE":
            embed.description = (
                "⚠️ **HLL backend unreachable or server offline.**\n\n"
                "Map voting is currently **offline**.\n"
                "The server will continue using its current map rotation."
            )
            if MAPVOTE_LAST_GAMESTATE_ERROR:
                embed.description += f"\n\n**Last backend error:** `{MAPVOTE_LAST_GAMESTATE_ERROR}`"
            embed.set_image(url=OFFLINE_CDN_IMAGE)

        elif status == "DISABLED":
            embed.description = (
                "⛔ **Map voting is disabled by staff.**\n\n"
                "The server is running the **default map rotation**.\n\n"
                f"**Current map:** {current}\n"
                f"**Score:** Allied `{allied_score}` — Axis `{axis_score}`\n"
                f"**Players:** Allied `{allied}` — Axis `{axis}`"
            )
            embed.set_image(url=DISABLED_CDN_IMAGE)

        elif status == "STANDBY":
            embed.description = (
                "🕓 **Server is in standby.**\n\n"
                "No players are in the game and the match timer is not running.\n"
                "Map voting will **start automatically** when a player joins "
                "and when the match timer begins.\n\n"
                f"**Incoming map:** {current}\n"
                f"**Time remaining:** `{raw_time}`\n"
                f"**Score:** Allied `{allied_score}` — Axis `{axis_score}`\n"
                f"**Players:** Allied `{allied}` — Axis `{axis}`"
            )
            embed.set_image(url=STANDBY_CDN_IMAGE)

        elif status == "ACTIVE":
            # Calculate vote time remaining
            vote_left_str = "—"
            if self.state.active and self.state.vote_end_at:
                vote_left = (self.state.vote_end_at - now).total_seconds()
                vote_left_str = fmt_vote_secs(vote_left)

            # Format live votes
            votetext = self._format_vote_results()

            desc = (
                f"✅ **Server active** — map voting available!\n\n"
                f"**Current map:** {current}\n"
                f"**Time remaining:** `{raw_time}`\n"
                f"**Score:** Allied `{allied_score}` — Axis `{axis_score}`\n"
                f"**Players:** Allied `{allied}` — Axis `{axis}`\n"
            )

            if self.state.active and self.state.vote_end_at:
                desc += f"**Vote closes in:** `{vote_left_str}`\n\n"
            else:
                desc += "\n"

            desc += f"**Live votes:**\n{votetext}"

            # Inline notices (instead of standalone Discord messages)
            if self._embed_vote_notice:
                desc += f"\n\n**Vote notice:** {self._embed_vote_notice}"
            if self._embed_last_result:
                desc += f"\n\n**Last update:** {self._embed_last_result}"
            embed.description = desc

            # Set map image
            img = MAP_CDN_IMAGES.get(current)
            if img:
                embed.set_image(url=img)

        else:
            embed.description = "Unknown status."
            embed.set_image(url=OFFLINE_CDN_IMAGE)

        # Show the last result outside ACTIVE as well (keeps info visible without extra messages)
        if status in ("DISABLED", "STANDBY") and self._embed_last_result:
            embed.description = (embed.description or "") + f"\n\n**Last update:** {self._embed_last_result}"

        return embed

    def _format_vote_results(self) -> str:
        """Format current vote results into a readable string."""
        if not self.state.active:
            return "*No active vote for this match (either finished or not started yet).*"
        
        if not self.state.vote_counts:
            return "*No votes yet.*"
        
        sorted_votes = sorted(
            self.state.vote_counts.items(),
            key=lambda x: x[1],
            reverse=True
        )

        # Reverse index: map_id -> [user_ids]
        voters_by_map: dict[str, list[int]] = {}
        if SHOW_VOTER_NAMES_IN_EMBED and self.state.user_votes:
            for user_id, voted_map_id in self.state.user_votes.items():
                voters_by_map.setdefault(voted_map_id, []).append(user_id)

        lines = []
        for map_id, count in sorted_votes:
            pretty = MAP_ID_TO_PRETTY.get(map_id, map_id)

            suffix = f"{count} vote{'s' if count != 1 else ''}"
            if SHOW_VOTER_NAMES_IN_EMBED:
                voter_ids = voters_by_map.get(map_id, [])
                if voter_ids:
                    # Stable-ish ordering for readability
                    voter_ids = sorted(voter_ids)

                    names: list[str] = []
                    for uid in voter_ids[:MAX_VOTER_NAMES_PER_MAP]:
                        nm = self.state.user_display_names.get(uid)
                        names.append(nm if nm else f"<@{uid}>")

                    remaining = max(0, len(voter_ids) - MAX_VOTER_NAMES_PER_MAP)
                    names_str = ", ".join(names)
                    if remaining:
                        names_str += f" (+{remaining} more)"
                    suffix += f" — {names_str}"

            lines.append(f"**{pretty}** — {suffix}")
        
        return "\n".join(lines)

    async def ensure_embed(self, status: str, gs: dict | None) -> discord.Message | None:
        """Ensure the mapvote embed exists and is updated in place."""
        async with self._embed_lock:
            channel_id = self.saved_channel_id or MAPVOTE_CHANNEL_ID
            channel = self.bot.get_channel(channel_id)
            if not channel or not isinstance(channel, discord.TextChannel):
                print("[MapVote] Vote channel invalid")
                return None

            msg = None
            if self.saved_message_id:
                try:
                    msg = await channel.fetch_message(self.saved_message_id)
                except discord.NotFound:
                    # Truly gone, allow re-creation below
                    msg = None
                except discord.HTTPException as e:
                    # Transient API error — skip this tick to avoid reposting
                    print("[MapVote] Fetch message HTTP error; will retry next tick:", e)
                    return None
                except Exception as e:
                    # Unknown transient error — do not recreate
                    print("[MapVote] Failed to fetch existing mapvote message:", e)
                    return None

            if self._requested_map:
                status = "REQUEST" if self.mapvote_enabled else "DISABLED"
            embed = self.build_embed(status, gs)

            # Attach view only when voting is active
            view = None
            if status == "ACTIVE" and self.state.active and self.state.options:
                if self.vote_view is None:
                    self.vote_view = MapVoteView(self.state, self)
                view = self.vote_view

            if msg is None:
                # Creation cooldown: avoid rapid double-creates (e.g., overlapping ticks)
                now_ts = asyncio.get_running_loop().time()
                if self._last_create_ts and (now_ts - self._last_create_ts) < 5:
                    # Recently created; skip re-creating
                    return None

                try:
                    msg = await channel.send(embed=embed, view=view)
                except Exception as e:
                    print("[MapVote] Failed to send mapvote message:", e)
                    return None

                self.saved_message_id = msg.id
                self.saved_channel_id = channel.id
                self._last_create_ts = now_ts
                self._save_state_file()
            else:
                try:
                    await msg.edit(embed=embed, view=view)
                except discord.HTTPException as e:
                    # Skip on transient edit errors (do not repost)
                    print("[MapVote] Failed to edit mapvote message (HTTP):", e)
                    return None
                except Exception as e:
                    print("[MapVote] Failed to edit mapvote message:", e)
                    return None

            # Update state references
            self.state.vote_channel = channel
            self.state.vote_message_id = msg.id

            return msg

    async def ensure_initial_embed(self):
        await self.refresh_status_embed()

    async def refresh_status_embed(self):
        gs = await self.get_cached_gamestate(force=False)
        status = classify_status(gs, self.mapvote_enabled)
        await self.ensure_embed(status, gs)

    async def refresh_active_embed(self, *, force: bool = False):
        gs = await self.get_cached_gamestate(force=force)
        if not gs:
            await self.ensure_embed("OFFLINE", None)
            return
        await self.ensure_embed("ACTIVE", gs)

    # --------------------------------------------------
    # Voting flow
    # --------------------------------------------------

    async def start_vote(self, gs: dict):
        """Start a new vote for the given match."""
        if self._requested_map or not self.mapvote_enabled or gs.get("time_remaining", 0) <= VOTE_END_OFFSET_SECONDS:
            return
        # Reset embed-only notices for new match
        self._embed_vote_notice = None
        self._embed_last_result = None

        # Reset state for this match
        self.state.reset_for_match(gs)

        # Build option list (exclude current map)
        pool = [(p, mid) for p, mid in MAPS.items() if mid != gs["current_map_id"]]
        random.shuffle(pool)
        pool = pool[:min(len(pool), OPTIONS_PER_VOTE, 25)]
        self.state.set_options({p: mid for p, mid in pool})
        if self.vote_view is not None:
            self.vote_view.stop()
            self.vote_view = None

        # Refresh embed into ACTIVE mode (with dropdown)
        await self.ensure_embed("ACTIVE", gs)

        print(f"[MapVote] Vote started for {gs['current_map_pretty']}")
        # Schedule the in-game broadcast for X minutes into the match.
        await self._schedule_broadcast_start()

    async def end_vote_and_queue(self, gs: dict):
        """End the current vote and update map rotation."""
        if not self.state.active or self._requested_map:
            return
        self.state.active = False
        self._cancel_task("_broadcast_start_task", extra_reset_attrs=["_broadcast_start_scheduled_for_match_id"])
        self._embed_vote_notice = None
        channel = self.state.vote_channel
        if not channel:
            print("[MapVote] end_vote_and_queue called with no channel")
            return

        # Resolve log destination for backend responses (can be a thread)
        log_channel = self.bot.get_channel(MAPVOTE_LOG_CHANNEL_ID)
        if log_channel is None:
            try:
                log_channel = await self.bot.fetch_channel(MAPVOTE_LOG_CHANNEL_ID)
            except Exception:
                log_channel = None

        if not isinstance(log_channel, (discord.TextChannel, discord.Thread)):
            log_channel = channel  # Fallback to vote channel

        async def apply_rotation(rotation):
            if self._requested_map or not self.mapvote_enabled:
                return None
            result = await rcon_set_rotation(rotation)
            if self._requested_map or not self.mapvote_enabled:
                return None
            if not result or result.get("failed") or result.get("error") or result.get("success") is False:
                self._embed_last_result = "Rotation update failed. Check the game server."
                await log_channel.send(self._embed_last_result)
                await self.refresh_status_embed()
                return None
            return result

        winner_id = None
        tied = self.state.winners_tied()
        if not tied:
            # No votes: use default rotation
            res = await apply_rotation(DEFAULT_ROTATION)
            if res is None:
                return

            await self.send_broadcast("NO_VOTES")
            self._embed_last_result = "No votes — default map rotation restored."
            await log_channel.send(f"Backend response (restored default rotation - no votes):\n```{res}```")
            print("[MapVote] Vote ended with no votes — restored default rotation.")
        else:
            if len(tied) == 1:
                winner_id = tied[0]
                pretty = MAP_ID_TO_PRETTY.get(winner_id, winner_id)
                winner_rotation = build_rotation_with_winner(winner_id)
                res = await apply_rotation(winner_rotation)
                if res is None:
                    return

                await self.send_broadcast("WINNER", winner=pretty)
                self._embed_last_result = f"🏆 Winner: {pretty}"
                self._schedule_set_next_map(winner_id=winner_id, pretty_name=pretty, log_channel=log_channel)

                await log_channel.send(
                    f"Backend response (set rotation with winner first; next-map follow-up in {ROTATION_TO_NEXT_MAP_DELAY_SECONDS}s):\n```{res}```"
                )
                print(f"[MapVote] Vote ended, winner {pretty}")
            else:
                # Tie: choose a random winner from tied maps and announce tie
                winner_id = random.choice(tied)
                pretty_winner = MAP_ID_TO_PRETTY.get(winner_id, winner_id)
                pretty_tied = [MAP_ID_TO_PRETTY.get(mid_t, mid_t) for mid_t in tied]

                winner_rotation = build_rotation_with_winner(winner_id)
                res = await apply_rotation(winner_rotation)
                if res is None:
                    return

                await self.send_broadcast("TIE", winner=pretty_winner, tied=", ".join(pretty_tied))
                self._embed_last_result = f"🤝 Tie: {pretty_winner} selected from {', '.join(pretty_tied)}"
                self._schedule_set_next_map(winner_id=winner_id, pretty_name=pretty_winner, log_channel=log_channel)

                await log_channel.send(
                    f"Backend response (tie - set rotation with random winner first; next-map follow-up in {ROTATION_TO_NEXT_MAP_DELAY_SECONDS}s):\n```{res}```"
                )
                print(f"[MapVote] Tie among {pretty_tied}. Random winner: {pretty_winner}")

        # Refresh embed to reflect that the vote is no longer active
        await self.refresh_status_embed()

    # --------------------------------------------------
    # Background loop — updates every second
    # --------------------------------------------------
    @tasks.loop(seconds=EMBED_UPDATE_INTERVAL)
    async def tick_task(self):
        # A midpoint change can take several minutes. Skip these ticks instead
        # of replaying missed polls when the map lock is released.
        if self._vote_lock.locked():
            return
        async with self._vote_lock:
            await self._tick_vote()

    async def _tick_vote(self):
        if self._requested_map and not self._requested_map.get("command_ms"):
            return
        gs = await self.get_cached_gamestate(force=bool(self._requested_map))
        if self._requested_map:
            await self._resume_requested_map(gs)
            return
        status = classify_status(gs, self.mapvote_enabled)

        # Status-based behaviour
        if status == "OFFLINE":
            await self.ensure_embed("OFFLINE", None)
            return

        if status == "DISABLED":
            await self.ensure_embed("DISABLED", gs)
            self.state.active = False
            return

        if status == "STANDBY":
            await self.ensure_embed("STANDBY", gs)
            self.state.active = False
            return

        if (
            status == "ACTIVE"
            and self.mapvote_enabled
            and not self.state.active
            and gs
            and gs.get("time_remaining", 0) > VOTE_END_OFFSET_SECONDS
        ):
            current_map_id = gs.get("current_map_id")
            previous_map_id = self.state.match_map_id
            if current_map_id and current_map_id != previous_map_id:
                print(f"[MapVote] Map change detected without match-start log ({previous_map_id} -> {current_map_id})")
                await self.start_vote(gs)
                return

        # ACTIVE - check audit logs on a slower cadence than embed redraws.
        now_ts = asyncio.get_running_loop().time()
        if (now_ts - self._last_match_log_check_ts) >= MATCH_LOG_CHECK_INTERVAL:
            self._last_match_log_check_ts = now_ts
            await self.check_match_events(gs)

        # Update embed
        await self.ensure_embed("ACTIVE", gs)

        # If a vote is active, handle countdown / end
        if self.state.active and self.state.vote_end_at:
            now = datetime.now(timezone.utc)
            remaining = (self.state.vote_end_at - now).total_seconds()

            if remaining <= 0:
                await self.end_vote_and_queue(gs)
                return

            # 2-minute warning
            warn_threshold = float(BROADCAST_SCHEDULE.get("ENDING_SOON", {}).get("vote_remaining_seconds", 120) or 120)
            if remaining <= warn_threshold and not self.state.warning_sent:
                self.state.warning_sent = True
                await self.send_broadcast("ENDING_SOON")
                self._embed_vote_notice = "⏳ Vote closes in 2 minutes!"

                # Force an immediate embed refresh so the notice appears right away
                await self.ensure_embed("ACTIVE", gs)

    async def check_match_events(self, gs: dict):
        """Check audit logs for match start/end events."""
        logs_data = await rcon_get_recent_logs(["Match Start", "Match Ended", "Match"], limit=100)
        if not logs_data or logs_data.get("error") or logs_data.get("failed"):
            return

        logs = logs_data.get("result", {}).get("logs", [])
        if not logs:
            return

        # Use timestamp_ms as stable ordering/identifier
        logs.sort(key=lambda x: x.get("timestamp_ms", 0))

        for log in logs:
            # Fallback to timestamp_ms when 'id' is not present
            log_id = log.get("timestamp_ms") or log.get("id") or 0
            action = (log.get("action") or "").strip().upper()

            # Skip already processed logs
            if self.last_processed_log_id and log_id <= self.last_processed_log_id:
                continue

            # Update last processed ID first to avoid double-processing
            self.last_processed_log_id = log_id
            self._save_state_file()

            # Normalize actions: API returns "MATCH START"/"MATCH ENDED" (sometimes "MATCH")
            if "MATCH START" in action or action == "MATCH":
                if not self.state.active and self.mapvote_enabled and gs:
                    print(f"[MapVote] MATCH START detected (#{log_id})")
                    await self.start_vote(gs)
            elif "MATCH END" in action:
                print(f"[MapVote] MATCH ENDED detected (#{log_id})")
                if self.state.active:
                    # End the vote immediately when the match ends
                    await self.end_vote_and_queue(gs)

    @tick_task.before_loop
    async def before_tick(self):
        print("[MapVote] Waiting until bot is ready before starting tick_task...")
        await self.bot.wait_until_ready()
        print("[MapVote] Bot ready, tick_task will now run.")

async def setup(bot: commands.Bot):
    await bot.add_cog(MapVote(bot))
