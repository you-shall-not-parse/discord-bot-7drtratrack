from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import deque
from itertools import islice
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from config import MAIN_GUILD_ID
from data_paths import data_path
from hll_API_backend import HLLBackendConfigError, HLLBackendError, get_hll_backend_client
from state_io import atomic_json_dump


LOGGER = logging.getLogger(__name__)
STATE_FILE = data_path("broadcast_killfeed.json")
SERVER_LABELS = {"server_2": "Public", "hllv": "HLLV"}
ADMIN_ROLE_ID = 1279832920479109160
POLL_SECONDS = 16  # One-second margin above Bifrost's 15-second minimum.
DISPLAY_SECONDS = 45
PAGE_SECONDS = 10
MAX_EVENT_AGE_SECONDS = 120
MAX_LINES = 5
WORKER_TIMEOUT_SECONDS = 45
RAW_KILL_RE = re.compile(
    r"^\s*(?:\[[^\]\r\n]*\]\s*)?"
    r"(?P<action>TEAM[ _]?KILL|KILL):\s*"
    r"(?P<killer>.+?)\([^()\r\n]+/[^()\r\n]*\)\s*->\s*"
    r"(?P<victim>.+?)\([^()\r\n]+/[^()\r\n]*\)\s+with\s+"
    r"(?P<weapon>[^\r\n]+)\s*$",
    re.IGNORECASE,
)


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


def format_kill(item: dict[str, Any]) -> str | None:
    action = str(item.get("action") or "").upper()
    data = item.get("data")
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            data = {"message": data}
    if not isinstance(data, dict):
        return None
    raw = data.get("message")
    if isinstance(raw, str):
        match = RAW_KILL_RE.fullmatch(raw)
        if match:
            data = match.groupdict()
            action = data["action"].upper()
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

    def ingest(self, logs: list[dict[str, Any]], now: float) -> None:
        for item in sorted(logs, key=lambda item: item.get("timestamp_ms", 0)):
            # Timestamp alone is not unique: several kills can share a second.
            key = json.dumps(item, sort_keys=True, ensure_ascii=True)
            if key in self.seen:
                continue
            self.seen.add(key)
            self.keys.append(key)
            while len(self.keys) > 4096:
                self.seen.discard(self.keys.popleft())
            if not self.primed:
                continue
            timestamp = float(item.get("timestamp_ms") or 0) / 1000
            if not now - MAX_EVENT_AGE_SECONDS < timestamp <= now + POLL_SECONDS:
                continue
            line = format_kill(item)
            if line:
                self.pending.append(line)
        self.primed = True

    def page_due(self, now: float) -> bool:
        return bool(self.pending) and (not self.lines or now >= self.page_started + PAGE_SECONDS)

    def render(self, now: float) -> str:
        # Preview only: queued events are removed after a successful API send.
        if self.page_due(now):
            return "\n".join(islice(self.pending, MAX_LINES))
        return "\n".join(line for stamp, line in self.lines if stamp > now - DISPLAY_SECONDS)

    def acknowledge(self, now: float) -> None:
        if self.page_due(now):
            page = [self.pending.popleft() for _ in range(min(MAX_LINES, len(self.pending)))]
            self.lines = deque((now, line) for line in page)
            self.page_started = now
            self.shown += len(page)
        else:
            self.lines = deque((stamp, line) for stamp, line in self.lines if stamp > now - DISPLAY_SECONDS)


class BroadcastKillfeed(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.enabled: set[str] = set()
        self.feeds: dict[str, RollingFeed] = {}
        self.locks = {server: asyncio.Lock() for server in SERVER_LABELS}
        self.retry_at: dict[str, float] = {}
        self.display_retry_at: dict[str, float] = {}
        self.next_poll_at: dict[str, float] = {}
        self.diagnostics: dict[str, dict[str, Any]] = {}
        self._workers: dict[tuple[str, bool], asyncio.Task[None]] = {}
        self._loaded = False
        try:
            with open(STATE_FILE, encoding="utf-8") as handle:
                state = json.load(handle)
            if isinstance(state, dict):
                self.enabled = {server for server in SERVER_LABELS if state.get(server) is True}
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
        if server not in self.enabled:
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
        backend = get_hll_backend_client(server)
        if backend.provider != "bifrost":
            raise HLLBackendConfigError("The broadcast kill feed requires the Bifrost backend")
        return backend

    async def _tick(self, server: str) -> None:
        async with self.locks[server]:
            if server not in self.enabled or time.monotonic() < self.retry_at.get(server, 0):
                return
            backend = self._backend(server)
            feed = self.feeds.setdefault(server, RollingFeed())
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
            await self._show_feed(server, backend, feed)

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

    async def _display_tick(self, server: str) -> None:
        async with self.locks[server]:
            if server not in self.enabled:
                return
            feed = self.feeds.get(server)
            if feed is not None:
                await self._show_feed(server, self._backend(server), feed)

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
        for server in SERVER_LABELS:
            self._launch_worker(server)

    @tasks.loop(seconds=1)
    async def display(self) -> None:
        # Local checks are cheap; send only changed banners or a due page.
        for server in SERVER_LABELS:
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
        text += "\nLog source: Bifrost raw server logs."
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
        errors = list(dict.fromkeys(str(diagnostic[key]) for key in ("log_error", "broadcast_error", "error") if diagnostic.get(key)))
        if errors:
            text += "\nLast error: " + "; ".join(errors)[:500]
        text += "\nUse `/killfeed action:test` with this server to check a banner without waiting for a kill."
        return text

    @app_commands.command(name="killfeed", description="Enable, disable or inspect the in-game broadcast kill feed")
    @app_commands.guilds(discord.Object(id=MAIN_GUILD_ID))
    @app_commands.check(_can_manage)
    @app_commands.choices(
        action=[app_commands.Choice(name=value, value=value) for value in ("on", "off", "status", "test")],
        server=[app_commands.Choice(name=label, value=key) for key, label in SERVER_LABELS.items()],
    )
    async def killfeed(self, interaction: discord.Interaction, action: str, server: str = "server_2") -> None:
        await interaction.response.defer(ephemeral=True)
        if server not in SERVER_LABELS or action not in {"on", "off", "status", "test"}:
            await interaction.followup.send("Choose a listed server and action.", ephemeral=True)
            return
        if action == "status":
            # A status request must not wait behind a stalled network worker.
            self._ensure_loops()
            await interaction.followup.send(self._status_text(server), ephemeral=True)
            return
        async with self.locks[server]:
            try:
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
                        f"Bifrost accepted the test banner for {SERVER_LABELS[server]}. Check that game server now. "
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
                            feed.ingest(await backend.get_killfeed_logs(), time.time())
                            self.feeds[server] = feed
                        updated.add(server)
                    else:
                        await backend.send_server_broadcast("")
                        updated.discard(server)
                    atomic_json_dump(STATE_FILE, {key: key in updated for key in SERVER_LABELS})
                    self.enabled = updated
                    self.retry_at.pop(server, None)
                    self.display_retry_at.pop(server, None)
                    self.next_poll_at.pop(server, None)
                    if action == "off":
                        self.feeds.pop(server, None)
            except (HLLBackendError, OSError) as exc:
                self.diagnostics.setdefault(server, {})["error"] = str(exc)
                LOGGER.warning("Could not change broadcast kill feed for %s: %s", server, exc)
                await interaction.followup.send(f"Could not change the kill feed: {exc}", ephemeral=True)
                return
            status = "enabled" if server in self.enabled else "disabled"
            text = f"{SERVER_LABELS[server]} broadcast kill feed: **{status}**."
            if action == "on":
                text += " Polls logs every 16 seconds; queues kills and shows five per page, advancing every 10 seconds while kills are waiting. The final page clears after 45 seconds. Disable Bifrost's broadcast rotation so it does not overwrite the feed."
            await interaction.followup.send(text, ephemeral=True)

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
        if isinstance(error, app_commands.CheckFailure):
            await interaction.response.send_message("Only server administrators or the server admin role can manage the kill feed.", ephemeral=True)
            return
        raise error


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(BroadcastKillfeed(bot))
