from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import deque
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path
from typing import Any

import discord
from dateutil.relativedelta import relativedelta
from discord import app_commands
from discord.ext import commands, tasks

from config import MAIN_GUILD_ID
from data_paths import data_path
from config.hll_API_config import configured_servers, get_hll_backend_provider
from hll_API_backend import HLLBackendError, get_hll_backend_client
from state_io import atomic_json_dump
from cogs.killfeed_challenges import (
    CHALLENGE_NAMES, DEFAULT_CHALLENGES, ChallengeTracker, active_challenges,
    challenge_rule, load_award, rules_messages,
)


LOGGER = logging.getLogger(__name__)
STATE_FILE = data_path("broadcast_killfeed.json")
SERVER_LABELS = {"server_2": "Public", "hllv": "HLLV"}
ACTIVE_SERVERS = configured_servers(SERVER_LABELS)
ADMIN_ROLE_ID = 1279832920479109160
POLL_SECONDS = 16  # One-second margin above Bifrost's 15-second minimum.
DISPLAY_SECONDS = 45
PAGE_SECONDS = 10
MAX_EVENT_AGE_SECONDS = 120
MAX_LINES = 5
WORKER_TIMEOUT_SECONDS = 45
WELCOME_MESSAGE = "Welcome to 7DR! this is our kill feed, join us at discord.gg/7DR"
RAW_MATCH_START_RE = re.compile(r"^\s*(?:\[[^\]\r\n]*\]\s*)?MATCH[ _]+START(?:ED)?\b", re.IGNORECASE)
RAW_KILL_RE = re.compile(
    r"^\s*(?:\[[^\]\r\n]*\]\s*)?"
    r"(?P<action>TEAM[ _]?KILL|KILL):\s*"
    r"(?P<killer>.+?)\([^()\r\n]+/(?P<killer_id>[^()\r\n]*)\)\s*->\s*"
    r"(?P<victim>.+?)\([^()\r\n]+/(?P<victim_id>[^()\r\n]*)\)\s+with\s+"
    r"(?P<weapon>[^\r\n]+)\s*$",
    re.IGNORECASE,
)
RAW_SUICIDE_RE = re.compile(
    r"^\s*(?:\[[^\]\r\n]*\]\s*)?SUICIDE:\s*(?P<player>.+?)\([^()\r\n]+/(?P<id>[^()\r\n]*)\)",
    re.IGNORECASE,
)


def _player_identity(data: dict[str, Any], role: str) -> tuple[str, str]:
    player = data.get(role)
    platform_id = data.get(f"{role}_id") or data.get(f"{role}Id")
    if isinstance(player, dict):
        platform_id = platform_id or player.get("playerId") or player.get("id")
    platform_id = str(platform_id or "").strip()
    return platform_id or _label(player, 128), platform_id


def _can_manage(interaction: discord.Interaction) -> bool:
    return isinstance(interaction.user, discord.Member) and (
        interaction.user.guild_permissions.administrator
        or any(role.id == ADMIN_ROLE_ID for role in interaction.user.roles)
    )


def _label(value: Any, limit: int) -> str:
    if isinstance(value, dict):
        value = value.get("name") or value.get("playerName")
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:limit]


def _event_data(item: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    action = str(item.get("action") or "").upper()
    data = item.get("data")
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            data = {"message": data}
    if not isinstance(data, dict):
        data = {}
    return action, data


def _is_match_start(item: dict[str, Any]) -> bool:
    action, data = _event_data(item)
    return action.replace("_", " ") in {"MATCH START", "MATCH STARTED"} or bool(
        RAW_MATCH_START_RE.match(str(data.get("message") or ""))
    )


def _kill_data(item: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    action, data = _event_data(item)
    raw = data.get("message")
    if isinstance(raw, str):
        match = RAW_KILL_RE.fullmatch(raw)
        if match:
            data = match.groupdict()
            action = data["action"].upper()
    return action, data


def format_kill(item: dict[str, Any]) -> str | None:
    action, data = _kill_data(item)
    if action not in {"KILL", "TEAM KILL", "TEAM_KILL", "TEAMKILL"}:
        return None
    killer = _label(data.get("killer"), 28)
    victim = _label(data.get("victim"), 28)
    if not killer or not victim:
        return None
    weapon = _label(data.get("weapon"), 24) or "KILL"
    prefix = "[TK] " if action != "KILL" else ""
    return f"{prefix}{killer} [{weapon}] {victim}"


class RollingFeed:
    def __init__(self) -> None:
        self.primed = False
        self.seen: set[str] = set()
        self.keys: deque[str] = deque()
        self.lines: deque[tuple[float, str]] = deque()
        self.pending: deque[str] = deque()
        self.page_started = 0.0
        self.shown = 0
        self.last_sent: str | None = None
        self.match_started: float | None = None
        self.tracker = ChallengeTracker()
        self.kill_counts = self.tracker.kills
        self.award: dict[str, Any] | None = None
        self.award_won = False
        self.announcements: deque[str] = deque()
        # Rewards survive match changes, unlike the old match's display queue.
        self.vip_awards: deque[dict[str, Any]] = deque()
        self.rules_pending: deque[str] = deque()
        self.rules_expires_at = 0.0

    def start_match(self, timestamp: float) -> None:
        self.match_started = timestamp
        self.pending.clear()
        self.lines.clear()
        self.announcements.clear()
        self.page_started = 0.0
        self.last_sent = None
        self.tracker = ChallengeTracker()
        self.kill_counts = self.tracker.kills
        self.award_won = False
        self.rules_pending.clear()
        self.rules_expires_at = timestamp + MAX_EVENT_AGE_SECONDS
        if self.primed:
            message = WELCOME_MESSAGE
            self.announcements.append(message)
            self.rules_pending.extend(rules_messages(self.award))

    def ingest(self, logs: list[dict[str, Any]], now: float) -> None:
        for item in sorted(logs, key=lambda item: (item.get("timestamp_ms", 0), not _is_match_start(item))):
            # Timestamp alone is not unique: several kills can share a second.
            key = json.dumps(item, sort_keys=True, ensure_ascii=True)
            if key in self.seen:
                continue
            self.seen.add(key)
            self.keys.append(key)
            while len(self.keys) > 4096:
                self.seen.discard(self.keys.popleft())
            timestamp = float(item.get("timestamp_ms") or 0) / 1000
            if timestamp > now + POLL_SECONDS:
                continue
            if _is_match_start(item):
                if self.match_started is None or timestamp > self.match_started:
                    self.start_match(timestamp)
                continue
            if self.match_started is not None and timestamp < self.match_started:
                continue
            line = format_kill(item)
            action, data = _kill_data(item)
            if self.match_started is not None:
                suicide = RAW_SUICIDE_RE.match(str(data.get("message") or ""))
                if suicide:
                    self.tracker.death(suicide["id"] or suicide["player"])
                elif action in {"SUICIDE", "DEATH"}:
                    self.tracker.death(_player_identity(data, "victim" if data.get("victim") else "player")[0])
            if line and self.match_started is not None:
                identity, platform_id = _player_identity(data, "killer")
                victim, _ = _player_identity(data, "victim")
                self.tracker.death(victim)
                if action != "KILL":
                    self.tracker.death(identity)
                if action == "KILL" and identity != victim:
                    killer = _label(data.get("killer"), 28)
                    result = self.tracker.kill(identity, _label(data.get("weapon"), 80), timestamp,
                                               active_challenges(self.award))
                    if result:
                        challenge, settings = result
                        self.award_won = True
                        if self.primed:
                            self.vip_awards.append({
                                "match_started": self.match_started,
                                "challenge": challenge,
                                "player_id": platform_id,
                                "player_name": _label(data.get("killer"), 128),
                                "kills": settings["target"],
                                "expires_at": (datetime.fromtimestamp(timestamp, timezone.utc)
                                               + relativedelta(months=settings["months"])).timestamp(),
                            })
                            self.announcements.append(
                                f"{killer}, congrats on reaching {settings['target']} kills" if challenge == "kills"
                                else f"{killer}, congrats on winning {CHALLENGE_NAMES[challenge]}!"
                            )
            if not self.primed:
                continue
            if not now - MAX_EVENT_AGE_SECONDS < timestamp <= now + POLL_SECONDS:
                continue
            if line:
                self.pending.append(line)
        self.primed = True

    def page_due(self, now: float) -> bool:
        return bool(self.announcements or self.pending) and (not self.lines or now >= self.page_started + PAGE_SECONDS)

    def render(self, now: float) -> str:
        # Preview only: queued events are removed after a successful API send.
        if self.page_due(now):
            if self.announcements:
                return self.announcements[0]
            return "\n".join(islice(self.pending, MAX_LINES))
        return "\n".join(line for stamp, line in self.lines if stamp > now - DISPLAY_SECONDS)

    def acknowledge(self, now: float) -> None:
        if self.page_due(now):
            if self.announcements:
                page = [self.announcements.popleft()]
            else:
                page = [self.pending.popleft() for _ in range(min(MAX_LINES, len(self.pending)))]
                self.shown += len(page)
            self.lines = deque((now, line) for line in page)
            self.page_started = now
        else:
            self.lines = deque((stamp, line) for stamp, line in self.lines if stamp > now - DISPLAY_SECONDS)


class BroadcastKillfeed(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.enabled: set[str] = set()
        self.awards: dict[str, dict[str, Any]] = {}
        self.feeds: dict[str, RollingFeed] = {}
        self.locks = {server: asyncio.Lock() for server in SERVER_LABELS}
        self.retry_at: dict[str, float] = {}
        self.display_retry_at: dict[str, float] = {}
        self.next_poll_at: dict[str, float] = {}
        self.diagnostics: dict[str, dict[str, Any]] = {}
        self._workers: dict[tuple[str, bool], asyncio.Task[None]] = {}
        self._loaded = False
        self.vip_state_file = Path(STATE_FILE).with_name("broadcast_killfeed_vip_awards.json")
        self.vip_awards: dict[str, dict[str, Any]] = {}
        self.vip_retry_at: dict[str, float] = {}
        self.rules_next_at: dict[str, float] = {}
        self._vip_state_error: str | None = None
        try:
            with self.vip_state_file.open(encoding="utf-8") as handle:
                rewards = json.load(handle)
            if not isinstance(rewards, dict) or any(not isinstance(value, dict) for value in rewards.values()):
                raise ValueError("Invalid VIP reward state")
            self.vip_awards = rewards
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as exc:
            # Avoid replacing an unreadable ledger and losing outstanding rewards.
            self._vip_state_error = f"Could not read VIP reward state: {exc}"
            LOGGER.exception("Could not read kill-feed VIP rewards")
        try:
            with open(STATE_FILE, encoding="utf-8") as handle:
                state = json.load(handle)
            if isinstance(state, dict):
                self.enabled = {server for server in SERVER_LABELS if state.get(server) is True}
                awards = state.get("awards", {})
                if isinstance(awards, dict):
                    for server in SERVER_LABELS:
                        award = awards.get(server)
                        if (loaded := load_award(award)):
                            self.awards[server] = loaded
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            LOGGER.exception("Could not read broadcast kill-feed settings")

    async def cog_load(self) -> None:
        self._loaded = True
        self._ensure_loops()
        self.watchdog.start()

    async def cog_unload(self) -> None:
        self._loaded = False
        self.poll.cancel()
        self.display.cancel()
        self.watchdog.cancel()
        for task in self._workers.values():
            task.cancel()
        tasks_to_finish = [loop.get_task() for loop in (self.poll, self.display, self.watchdog) if loop.get_task() is not None]
        await asyncio.gather(*tasks_to_finish, *self._workers.values(), return_exceptions=True)
        self._workers.clear()

    def _ensure_loops(self) -> None:
        if not self._loaded:
            return
        for name in ("poll", "display"):
            loop = getattr(self, name)
            if not loop.is_running():
                if loop.get_task() is not None:
                    previous = loop.get_task()
                    if previous.done() and not previous.cancelled():
                        previous.exception()
                    LOGGER.warning("Restarting stopped broadcast kill feed %s scheduler", name)
                loop.start()

    def _launch_worker(self, server: str, *, display_only: bool = False) -> None:
        pending_rewards = display_only and (
            bool(self.feeds.get(server) and self.feeds[server].vip_awards)
            or bool(self.feeds.get(server) and self.feeds[server].rules_pending)
            or any(reward.get("server") == server and not reward.get("done") for reward in self.vip_awards.values())
        )
        if server not in self.enabled and not pending_rewards:
            return
        key = (server, display_only)
        previous = self._workers.get(key)
        if previous is not None and not previous.done():
            return
        if previous is not None and not previous.cancelled():
            # Retrieve any exception so failed tasks are never silent.
            failure = previous.exception()
            if failure is not None:
                LOGGER.error("Broadcast kill feed worker stopped for %s: %r", server, failure)
        self._workers[key] = asyncio.create_task(
            self._bounded_tick(server, display_only=display_only),
            name=f"killfeed:{server}:{'display' if display_only else 'poll'}",
        )

    async def _bounded_tick(self, server: str, *, display_only: bool = False) -> None:
        try:
            async with asyncio.timeout(WORKER_TIMEOUT_SECONDS):
                await self._run_tick(server, display_only=display_only)
        except TimeoutError:
            source = "broadcast" if display_only else "log"
            error = HLLBackendError(f"{source.capitalize()} worker timed out after {WORKER_TIMEOUT_SECONDS} seconds; retry scheduled")
            self._record_api_error(server, error, source=source)
            LOGGER.warning("Broadcast kill feed %s: %s", server, error)

    def _backend(self, server: str):
        return get_hll_backend_client(server)

    async def _tick(self, server: str) -> None:
        async with self.locks[server]:
            if server not in self.enabled or time.monotonic() < self.retry_at.get(server, 0):
                return
            backend = self._backend(server)
            feed = self.feeds.setdefault(server, RollingFeed())
            feed.award = self.awards.get(server)
            self.diagnostics.setdefault(server, {})["log_attempt"] = time.time()
            try:
                logs = await backend.get_killfeed_logs()
            except HLLBackendError as exc:
                self._record_api_error(server, exc, source="log")
                raise
            diagnostic = self.diagnostics.setdefault(server, {})
            diagnostic.update(
                last_poll=time.time(),
                logs=len(logs),
                latest_log_time=max((float(item.get("timestamp_ms") or 0) / 1000 for item in logs), default=0),
                recognised_kills=sum(format_kill(item) is not None for item in logs),
                recent_kills=sum(
                    format_kill(item) is not None
                    and time.time() - DISPLAY_SECONDS < float(item.get("timestamp_ms") or 0) / 1000 <= time.time() + POLL_SECONDS
                    for item in logs
                ),
                error=None,
                log_error=None,
            )
            feed.ingest(logs, time.time())
            self._save_new_vip_awards(server, feed)
            await self._show_feed(server, backend, feed)

    def _save_new_vip_awards(self, server: str, feed: RollingFeed) -> None:
        if not feed.vip_awards:
            return
        try:
            if self._vip_state_error:
                raise OSError(self._vip_state_error)
            updated = self.vip_awards.copy()
            for reward in feed.vip_awards:
                key = f"{server}:{reward['match_started']}"
                challenge = reward.get("challenge", "kills")
                if challenge != "kills":
                    key += f":{challenge}"
                # Check the durable ledger as well as match-local tracking.
                if reward.get("player_id") and any(
                    existing.get("server") == server
                    and existing.get("match_started") == reward["match_started"]
                    and existing.get("player_id") == reward["player_id"]
                    for existing in updated.values()
                ):
                    continue
                updated.setdefault(key, {**reward, "server": server, "done": False})
            atomic_json_dump(self.vip_state_file, updated)
            self.vip_awards = updated
            feed.vip_awards.clear()
            self.diagnostics.setdefault(server, {})["vip_error"] = None
        except OSError as exc:
            self.diagnostics.setdefault(server, {})["vip_error"] = str(exc)
            LOGGER.warning("Could not save kill-feed VIP reward for %s: %s", server, exc)

    async def _grant_pending_vip(self, server: str, backend: Any) -> None:
        if self._vip_state_error:
            return
        for key, reward in self.vip_awards.items():
            if reward.get("server") != server or reward.get("done"):
                continue
            if time.monotonic() < self.vip_retry_at.get(key, 0):
                continue
            try:
                if not reward.get("player_id"):
                    raise HLLBackendError("Winner's platform ID is missing from the kill log; VIP cannot be granted by name")
                await backend.grant_vip_until(reward["player_id"], reward["player_name"], reward["expires_at"])
                updated = {**self.vip_awards, key: {**reward, "done": True}}
                atomic_json_dump(self.vip_state_file, updated)
                self.vip_awards = updated
                self.diagnostics.setdefault(server, {}).update(vip_error=None, last_vip_player=reward["player_name"])
            except (HLLBackendError, OSError) as exc:
                delay = exc.retry_after if isinstance(exc, HLLBackendError) else None
                self.vip_retry_at[key] = time.monotonic() + max(1, delay if delay is not None else 60)
                self.diagnostics.setdefault(server, {})["vip_error"] = str(exc)
                LOGGER.warning("Kill-feed VIP reward for %s failed: %s", server, exc)
            # One reward per tick keeps broadcasts and polling responsive.
            return

    async def _show_feed(self, server: str, backend: Any, feed: RollingFeed) -> None:
        if time.monotonic() < self.display_retry_at.get(server, 0):
            return
        now = time.time()
        message = feed.render(now)
        if message != feed.last_sent or feed.page_due(now):
            try:
                await backend.send_server_broadcast(message)
            except HLLBackendError as exc:
                self._record_api_error(server, exc, source="broadcast")
                raise
            # No other operation can change the queue while this server is locked.
            feed.acknowledge(time.time())
            feed.last_sent = message
            self.diagnostics.setdefault(server, {}).update(
                last_broadcast=time.time(), banner_lines=len(message.splitlines()), error=None,
                broadcast_error=None,
            )

    async def _send_rules(self, server: str, backend: Any, feed: RollingFeed) -> None:
        if time.time() > feed.rules_expires_at:
            feed.rules_pending.clear()
        if not feed.rules_pending or time.monotonic() < self.rules_next_at.get(server, 0):
            return
        # At most ten calls/minute, leaving headroom below Bifrost's 12/minute limit.
        self.rules_next_at[server] = time.monotonic() + 6
        try:
            result = await backend.send_mapvote_message_to_all(feed.rules_pending[0])
            # CRCON MessageAllPlayers acknowledges the command with a boolean.
            if result.get("_provider") == "crcon":
                if result.get("result") is not True:
                    raise HLLBackendError("CRCON did not acknowledge the rules message")
            elif result.get("playersNotified", 0) <= 0:
                self.diagnostics.setdefault(server, {})["rules_error"] = "Rules message reached no players; retry scheduled"
                return
            feed.rules_pending.popleft()
            self.diagnostics.setdefault(server, {}).update(rules_error=None, last_rules_message=time.time())
        except HLLBackendError as exc:
            self.rules_next_at[server] = time.monotonic() + max(6, exc.retry_after if exc.retry_after is not None else 60)
            self.diagnostics.setdefault(server, {})["rules_error"] = str(exc)
            LOGGER.warning("Kill-feed challenge rules for %s failed: %s", server, exc)

    async def _display_tick(self, server: str) -> None:
        async with self.locks[server]:
            feed = self.feeds.get(server)
            if feed is not None:
                self._save_new_vip_awards(server, feed)
                await self._send_rules(server, self._backend(server), feed)
            try:
                if feed is not None and server in self.enabled:
                    await self._show_feed(server, self._backend(server), feed)
            finally:
                if any(reward.get("server") == server and not reward.get("done") for reward in self.vip_awards.values()):
                    await self._grant_pending_vip(server, self._backend(server))

    def _record_api_error(self, server: str, exc: HLLBackendError, *, source: str) -> None:
        delay = max(1.0, exc.retry_after) if exc.retry_after is not None else 60.0
        retry_at = time.monotonic() + delay
        if source == "log":
            self.retry_at[server] = retry_at
            self.next_poll_at[server] = retry_at
        else:
            self.display_retry_at[server] = retry_at
        self.diagnostics.setdefault(server, {})[f"{source}_error"] = str(exc)

    async def _run_tick(self, server: str, *, display_only: bool = False) -> None:
        try:
            if display_only:
                await self._display_tick(server)
            else:
                if time.monotonic() < self.next_poll_at.get(server, 0):
                    return
                self.next_poll_at[server] = time.monotonic() + POLL_SECONDS
                await self._tick(server)
        except HLLBackendError as exc:
            self.diagnostics.setdefault(server, {})["error"] = str(exc)
            LOGGER.warning("Broadcast kill feed %s: %s", server, exc)
        except Exception:
            self.diagnostics.setdefault(server, {})["error"] = "Unexpected error; see bot.log.txt"
            LOGGER.exception("Broadcast kill feed failed for %s", server)

    @tasks.loop(seconds=1)
    async def poll(self) -> None:
        for server in ACTIVE_SERVERS:
            self._launch_worker(server)

    @tasks.loop(seconds=1)
    async def display(self) -> None:
        # Local checks are cheap; send only changed banners or a due page.
        for server in ACTIVE_SERVERS:
            self._launch_worker(server, display_only=True)

    @tasks.loop(seconds=10)
    async def watchdog(self) -> None:
        self._ensure_loops()

    @poll.error
    async def poll_error(self, error: BaseException) -> None:
        LOGGER.error("Broadcast kill feed poll scheduler stopped", exc_info=(type(error), error, error.__traceback__))

    @display.error
    async def display_error(self, error: BaseException) -> None:
        LOGGER.error("Broadcast kill feed display scheduler stopped", exc_info=(type(error), error, error.__traceback__))

    @display.before_loop
    async def before_display(self) -> None:
        await self.bot.wait_until_ready()

    @poll.before_loop
    async def before_poll(self) -> None:
        await self.bot.wait_until_ready()

    def _status_text(self, server: str) -> str:
        status = "enabled" if server in self.enabled else "disabled"
        diagnostic = self.diagnostics.get(server, {})
        feed = self.feeds.get(server)
        text = f"{SERVER_LABELS[server]} broadcast kill feed: **{status}**."
        text += f"\nLog source: {get_hll_backend_provider().upper()} server logs."
        award = self.awards.get(server)
        if award:
            text += "\nChallenges (one VIP prize per player per match):"
            for name, settings in active_challenges(award).items():
                text += f"\n{challenge_rule(name, settings)}; {settings['months']} months VIP."
        else:
            text += "\nAwards: disabled."
        pending_vip = sum(reward.get("server") == server and not reward.get("done") for reward in self.vip_awards.values())
        text += f"\nVIP rewards pending: {pending_vip}."
        text += f"\nRules messages waiting: {len(feed.rules_pending) if feed else 0}."
        if diagnostic.get("last_rules_message"):
            text += f"\nLast rules message accepted: <t:{int(diagnostic['last_rules_message'])}:R>."
        if diagnostic.get("last_vip_player"):
            text += f"\nLast VIP reward processed: {diagnostic['last_vip_player']}."
        if self._vip_state_error:
            text += f"\nVIP reward storage error: {self._vip_state_error}."
        text += f"\nKills queued: {len(feed.pending) if feed else 0}; sent in pages since startup: {feed.shown if feed else 0}."
        text += f"\nSchedulers: polling {'running' if self.poll.is_running() else 'stopped'}, display {'running' if self.display.is_running() else 'stopped'}."
        busy = [name for display_only, name in ((False, "polling"), (True, "display"))
                if (task := self._workers.get((server, display_only))) is not None and not task.done()]
        text += "\nActive workers: " + (", ".join(busy) if busy else "none (idle)") + "."
        attempt = diagnostic.get("log_attempt")
        if attempt:
            text += f"\nLast log request started: <t:{int(attempt)}:R>."
        now = time.monotonic()
        log_wait = max(0, self.retry_at.get(server, 0) - now)
        broadcast_wait = max(0, self.display_retry_at.get(server, 0) - now)
        if log_wait or broadcast_wait:
            text += f"\nCooldown remaining: logs {log_wait:.0f}s; broadcast {broadcast_wait:.0f}s."
        last_poll = diagnostic.get("last_poll")
        text += f"\nLast successful log poll: <t:{int(last_poll)}:R>." if last_poll else "\nNo successful log poll since startup."
        if last_poll:
            text += (
                f"\nLogs returned: {diagnostic['logs']}; recognised kills/TKs: {diagnostic['recognised_kills']}; "
                f"within the last {DISPLAY_SECONDS} seconds: {diagnostic['recent_kills']}."
            )
            latest = diagnostic.get("latest_log_time")
            if latest:
                text += f"\nNewest log entry: <t:{int(latest)}:R>."
        last_broadcast = diagnostic.get("last_broadcast")
        if last_broadcast:
            text += f"\nLast accepted broadcast: <t:{int(last_broadcast)}:R> ({diagnostic['banner_lines']} lines)."
        else:
            text += "\nNo broadcast accepted since startup."
        errors = list(dict.fromkeys(str(diagnostic[key]) for key in ("log_error", "broadcast_error", "rules_error", "vip_error", "error") if diagnostic.get(key)))
        if errors:
            text += "\nLast error: " + "; ".join(errors)[:500]
        text += "\nUse `/killfeed action:test` with this server to check a banner without waiting for a kill."
        return text

    @app_commands.command(name="killfeed", description="Enable, disable or inspect the in-game broadcast kill feed")
    @app_commands.guilds(discord.Object(id=MAIN_GUILD_ID))
    @app_commands.check(_can_manage)
    @app_commands.choices(
        action=[app_commands.Choice(name=value, value=value) for value in ("on", "off", "status", "test", "rules_test")],
        server=[app_commands.Choice(name=label, value=key) for key, label in ACTIVE_SERVERS.items()],
        challenge=[app_commands.Choice(name="All mini challenges", value="all")]
                  + [app_commands.Choice(name=label, value=name) for name, label in CHALLENGE_NAMES.items()],
    )
    @app_commands.describe(
        award_kills="Kill target for the selected challenge (use with action:on; default challenge is total kills)",
        awards="Enable configured awards or disable them (use with action:on)",
        challenge="Choose one challenge to configure, or enable all mini challenges",
        vip_months="VIP prize in calendar months (default 3)",
    )
    async def killfeed(
        self, interaction: discord.Interaction, action: str, server: str = "server_2",
        award_kills: app_commands.Range[int, 1, 10000] | None = None,
        awards: bool | None = None,
        challenge: str | None = None,
        vip_months: app_commands.Range[int, 1, 12] | None = None,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        if server not in SERVER_LABELS or action not in {"on", "off", "status", "test", "rules_test"}:
            await interaction.followup.send("Choose a listed server and action.", ephemeral=True)
            return
        configuring = any(value is not None for value in (award_kills, awards, challenge, vip_months))
        if configuring and action != "on":
            await interaction.followup.send("Use action:on to configure awards.", ephemeral=True)
            return
        updated_awards = self.awards.copy()
        if challenge is not None and challenge not in {*CHALLENGE_NAMES, "all"}:
            await interaction.followup.send("Choose a listed challenge.", ephemeral=True)
            return
        if award_kills is not None and challenge in {"first_blood", "quick_double", "melee", "all"}:
            await interaction.followup.send("This challenge has a fixed target. Set award_kills for kill target, streak or sidearm.", ephemeral=True)
            return
        if awards is False:
            if any(value is not None for value in (award_kills, challenge, vip_months)):
                await interaction.followup.send("Enable awards when providing a kill target.", ephemeral=True)
                return
            updated_awards.pop(server, None)
        elif challenge is not None or vip_months is not None:
            selected = challenge or "kills"
            current = {name: settings.copy() for name, settings in active_challenges(updated_awards.get(server)).items()}
            names = list(DEFAULT_CHALLENGES) if selected == "all" else [selected]
            for name in names:
                settings = current.get(name, DEFAULT_CHALLENGES.get(name, {"target": 50, "months": 3})).copy()
                if award_kills is not None:
                    settings["target"] = award_kills
                if vip_months is not None:
                    settings["months"] = vip_months
                current[name] = settings
            updated_awards[server] = {"challenges": current}
        elif award_kills is not None and "challenges" in updated_awards.get(server, {}):
            current = {name: settings.copy() for name, settings in active_challenges(updated_awards[server]).items()}
            current["kills"] = {**current.get("kills", {"months": 3}), "target": award_kills}
            updated_awards[server] = {"challenges": current}
        elif award_kills is not None:
            updated_awards[server] = {"kills": award_kills}
        elif awards is True and server not in updated_awards:
            await interaction.followup.send("Provide award_kills to enable awards.", ephemeral=True)
            return
        if action == "status":
            # A status request must not wait behind a stalled network worker.
            self._ensure_loops()
            text = self._status_text(server)
            for start in range(0, len(text), 1900):
                await interaction.followup.send(text[start:start + 1900], ephemeral=True)
            return
        async with self.locks[server]:
            try:
                if action == "rules_test":
                    messages = rules_messages(self.awards.get(server))
                    if not messages:
                        await interaction.followup.send("Configure challenges first with action:on challenge:all.", ephemeral=True)
                        return
                    feed = self.feeds.setdefault(server, RollingFeed())
                    feed.rules_pending = deque(messages)
                    feed.rules_expires_at = time.time() + MAX_EVENT_AGE_SECONDS
                    await self._send_rules(server, self._backend(server), feed)
                    await interaction.followup.send("Challenge rules queued for this server, one message every 6 seconds. This test grants no VIP. Check action:status for delivery errors.", ephemeral=True)
                    return
                if action == "test":
                    message = "KILL FEED TEST | SoldierOne [M1 GARAND] EnemyPlayer | [TK] SoldierTwo [RIFLE] FriendlyPlayer"
                    await self._backend(server).send_server_broadcast(message)
                    # Keep the test visible long enough to check it in game.
                    feed = self.feeds.setdefault(server, RollingFeed())
                    feed.lines.clear()
                    feed.lines.append((time.time(), message))
                    feed.page_started = time.time()
                    feed.last_sent = message
                    self.diagnostics.setdefault(server, {}).update(
                        last_broadcast=time.time(), banner_lines=1, error=None,
                    )
                    await interaction.followup.send(
                        f"The server accepted the test banner for {SERVER_LABELS[server]}. Check that game server now. "
                        "An enabled feed keeps the test for up to 45 seconds, or advances to queued kills after 10 seconds. "
                        "If the feed is disabled, use `/killfeed action:off` with the same server to clear the test.",
                        ephemeral=True,
                    )
                    return
                if action != "status":
                    backend = self._backend(server)
                    updated = self.enabled.copy()
                    if action == "on":
                        if server not in updated:
                            # Establish a baseline before enabling; never replay old kills.
                            feed = RollingFeed()
                            feed.award = updated_awards.get(server)
                            feed.ingest(await backend.get_killfeed_logs(), time.time())
                            self.feeds[server] = feed
                        updated.add(server)
                    else:
                        await backend.send_server_broadcast("")
                        if server in self.feeds:
                            self._save_new_vip_awards(server, self.feeds[server])
                        updated.discard(server)
                    state = {key: key in updated for key in SERVER_LABELS}
                    if updated_awards:
                        state["awards"] = updated_awards
                    atomic_json_dump(STATE_FILE, state)
                    self.awards = updated_awards
                    if server in self.feeds:
                        self.feeds[server].award = self.awards.get(server)
                    self.enabled = updated
                    self.retry_at.pop(server, None)
                    self.display_retry_at.pop(server, None)
                    self.next_poll_at.pop(server, None)
                    if action == "off" and not (self.feeds.get(server) and self.feeds[server].vip_awards):
                        self.feeds.pop(server, None)
            except (HLLBackendError, OSError) as exc:
                self.diagnostics.setdefault(server, {})["error"] = str(exc)
                LOGGER.warning("Could not change broadcast kill feed for %s: %s", server, exc)
                await interaction.followup.send(f"Could not change the kill feed: {exc}", ephemeral=True)
                return
            status = "enabled" if server in self.enabled else "disabled"
            text = f"{SERVER_LABELS[server]} broadcast kill feed: **{status}**."
            if action == "on":
                text += " Polls logs every 16 seconds; queues kills and shows five per page, advancing every 10 seconds while kills are waiting. The final page clears after 45 seconds. Disable automatic broadcast rotation so it does not overwrite the feed."
                award = self.awards.get(server)
                text += (f" Challenges enabled: {', '.join(CHALLENGE_NAMES[name] for name in active_challenges(award))}. Rules are announced at the next match start. One VIP prize per player per match."
                         if award else " Awards disabled.")
            await interaction.followup.send(text, ephemeral=True)

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
        if isinstance(error, app_commands.CheckFailure):
            await interaction.response.send_message("Only server administrators or the server admin role can manage the kill feed.", ephemeral=True)
            return
        raise error


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(BroadcastKillfeed(bot))
