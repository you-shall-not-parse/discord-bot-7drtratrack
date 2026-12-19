from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import time
import urllib.parse
from datetime import datetime, timezone
from typing import Any, Callable, Protocol

import requests

from config.hll_API_config import (
    get_hll_backend_default_server_name,
    get_hll_backend_server_config,
)


logger = logging.getLogger("HLLBackend")
ADMIN_CAM_ROLE = "Spectator"
PERMANENT_VIP = datetime(3000, 1, 1, tzinfo=timezone.utc)


class HLLBackendError(RuntimeError):
    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class HLLBackendConfigError(HLLBackendError):
    pass


def vip_expiry(vip: dict[str, Any]) -> datetime | None:
    """CRCON v12.4 uses 3000-01-01 UTC for indefinite VIPs, or null without a DB record."""
    if "vip_expiration" not in vip:
        raise HLLBackendError("Missing CRCON VIP expiry field")
    raw = vip["vip_expiration"]
    if raw is None:
        return None
    try:
        expires = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        expires = expires.astimezone(timezone.utc)
    except (ValueError, OverflowError) as exc:
        raise HLLBackendError("Unrecognised VIP expiry, leaving unchanged") from exc
    return None if expires >= PERMANENT_VIP else expires


class HLLBackendClient(Protocol):
    provider: str

    async def resolve_player_id_by_name(self, player_name: str) -> str | None:
        ...

    async def get_connected_player_count(self) -> int:
        ...

    async def get_mapvote_game_state(self) -> dict[str, Any] | None:
        ...

    async def get_mapvote_logs(self) -> list[dict[str, Any]]:
        ...

    async def get_killfeed_logs(self) -> list[dict[str, Any]]:
        ...

    async def set_mapvote_rotation(self, map_ids: list[str]) -> dict[str, Any]:
        ...

    async def set_mapvote_next_map(self, map_id: str) -> dict[str, Any]:
        ...

    async def send_mapvote_message_to_all(self, message: str) -> dict[str, Any]:
        ...

    async def send_server_broadcast(self, message: str) -> dict[str, Any]:
        ...

    async def grant_vip_until(self, player_id: str, player_name: str, expires_at: float) -> None:
        ...

    async def get_vips(self) -> dict[str, dict[str, Any]]:
        ...

    async def update_role_vip(
        self, player_id: str, expected: dict[str, Any] | None, *,
        grant_name: str | None, roster_current: Callable[[], bool],
    ) -> None:
        ...

    async def get_available_maps(self) -> list[dict[str, Any]]:
        ...

    async def change_map(self, map_rcon_name: str) -> dict[str, Any]:
        ...

    async def get_all_sector_options(self) -> list[dict[str, Any]]:
        ...

    async def get_sector_options(self) -> dict[str, Any]:
        ...

    async def set_sector_layout(self, map_rcon_name: str, sectors: list[str]) -> dict[str, Any]:
        ...

    async def grant_admin_cam(self, player_id: str, player_name: str) -> None:
        ...

    async def revoke_admin_cam(self, player_id: str) -> None:
        ...


def _extract_error_message(payload: Any) -> str:
    if isinstance(payload, dict):
        for key in ("message", "error", "detail"):
            value = payload.get(key)
            if value:
                return str(value)
        errors = payload.get("errors")
        if isinstance(errors, list):
            messages = []
            for item in errors:
                if isinstance(item, dict):
                    message = item.get("message") or item.get("detail") or item.get("error")
                    if message:
                        messages.append(str(message))
                elif item:
                    messages.append(str(item))
            if messages:
                return "; ".join(messages)
    if isinstance(payload, list):
        messages = []
        for item in payload:
            if isinstance(item, dict):
                message = item.get("message") or item.get("detail") or item.get("error")
                if message:
                    messages.append(str(message))
            elif item:
                messages.append(str(item))
        if messages:
            return "; ".join(messages)
    if isinstance(payload, str) and payload.strip():
        return payload.strip()
    return "Unknown error"


class CRCONBackendClient:
    provider = "crcon"

    def __init__(self, server_config: dict[str, Any]) -> None:
        crcon_config = server_config.get("crcon") or {}
        panel_url = str(crcon_config.get("panel_url") or "").strip()
        self.panel_url = panel_url.rstrip("/")
        if self.panel_url and not self.panel_url.endswith("/api"):
            self.panel_url += "/api"
        self._vip_lock = asyncio.Lock()
        self.api_key_env = str(crcon_config.get("api_key_env") or "CRCON_API_KEY")

    def _api_key(self) -> str:
        return os.getenv(self.api_key_env, "").strip()

    async def _call(self, endpoint: str, payload: dict | None = None) -> Any:
        method = "GET" if payload is None else "POST"
        status, body = await self._request(method, endpoint, payload)
        if not 200 <= status < 300 or not isinstance(body, dict) or "result" not in body:
            raise HLLBackendError(f"CRCON {endpoint.split('?')[0]}: invalid response (HTTP {status})")
        if body.get("failed") or body.get("error") or (method == "POST" and body["result"] is False):
            raise HLLBackendError(_extract_error_message(body))
        return body["result"]

    async def _write(self, endpoint: str, **fields) -> dict[str, Any]:
        result = await self._call(endpoint, fields)
        return {"success": True, "result": result, "_provider": self.provider}

    async def send_server_broadcast(self, message: str) -> dict[str, Any]:
        return await self._write("set_broadcast", message=message)

    async def get_killfeed_logs(self) -> list[dict[str, Any]]:
        events = []
        for row in await self.get_mapvote_logs():
            action = str(row.get("action") or "").upper().replace("_", " ")
            stamp = row.get("timestamp_ms")
            if not isinstance(stamp, (int, float)) or stamp <= 0:
                continue
            data = {"killer": row.get("player_name_1"), "killer_id": row.get("player_id_1"),
                    "victim": row.get("player_name_2"), "victim_id": row.get("player_id_2"),
                    "player": row.get("player_name_1"), "player_id": row.get("player_id_1"),
                    "weapon": row.get("weapon")}
            if action in {"KILL", "TEAM KILL", "TEAMKILL", "SUICIDE", "MATCH START"} and not data["victim"]:
                data["message"] = row.get("line_without_time") or row.get("raw") or ""
            events.append({"action": action, "timestamp_ms": stamp, "data": data})
        return events

    async def get_vips(self) -> dict[str, dict[str, Any]]:
        rows = await self._call("get_vip_ids")
        if not isinstance(rows, list):
            raise HLLBackendError("Invalid CRCON VIP list")
        indexed = {}
        for row in rows:
            key = str(row.get("player_id") or "").strip().casefold() if isinstance(row, dict) else ""
            if not key or key in indexed:
                raise HLLBackendError("Missing or duplicate CRCON VIP ID")
            indexed[key] = row
        return indexed

    async def update_role_vip(
        self, player_id: str, expected: dict[str, Any] | None, *,
        grant_name: str | None, roster_current: Callable[[], bool],
    ) -> None:
        """Recheck under the reward lock before granting or removing a permanent role VIP."""
        if not player_id.strip():
            raise HLLBackendError("Invalid role VIP")
        async with self._vip_lock:
            current = (await self.get_vips()).get(player_id.strip().casefold())
            if current != expected or not roster_current():
                raise HLLBackendError("VIP or Discord role changed during sync, retrying on the next check")
            if grant_name is None:
                if not current or vip_expiry(current) is not None:
                    raise HLLBackendError("Cannot revoke an absent or timed VIP")
                result = await self._write("remove_vip", player_id=player_id)
            else:
                result = await self._write("add_vip", player_id=player_id, description=grant_name,
                                           expiration=PERMANENT_VIP.isoformat())
            if result["result"] is not True:
                raise HLLBackendError("CRCON did not acknowledge the VIP change")
            updated = (await self.get_vips()).get(player_id.strip().casefold())
            if grant_name is None:
                if updated is not None:
                    raise HLLBackendError("CRCON has not confirmed VIP removal")
            elif not updated or vip_expiry(updated) is not None:
                raise HLLBackendError("CRCON has not confirmed permanent VIP")

    async def grant_vip_until(self, player_id: str, player_name: str, expires_at: float) -> None:
        if not player_id.strip() or not player_name.strip() or not math.isfinite(expires_at):
            raise HLLBackendError("Invalid VIP reward")
        if expires_at <= time.time():
            return
        async with self._vip_lock:
            vip = (await self.get_vips()).get(player_id.strip().casefold())
            if vip:
                current = vip_expiry(vip)
                if current is None or current >= datetime.fromtimestamp(expires_at, timezone.utc):
                    return
            if expires_at > time.time():
                await self._write("add_vip", player_id=player_id, description=player_name,
                                  expiration=datetime.fromtimestamp(expires_at, timezone.utc).isoformat())

    async def remove_vip(self, player_id: str) -> None:
        if not player_id.strip():
            raise HLLBackendError("A player ID is required")
        async with self._vip_lock:
            await self._write("remove_vip", player_id=player_id)

    def _auth_headers(self) -> dict[str, str]:
        api_key = self._api_key()
        if not api_key:
            raise HLLBackendConfigError(f"{self.api_key_env} is not configured for the selected HLL backend")
        return {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

    async def _request(self, method: str, endpoint: str, payload: dict[str, Any] | None = None) -> tuple[int, Any]:
        headers = self._auth_headers()
        if not self.panel_url:
            raise HLLBackendConfigError("CRCON_PANEL_URL is not configured for this server")
        parsed = urllib.parse.urlsplit(self.panel_url)
        if (not parsed.hostname or parsed.username or parsed.query or parsed.fragment or
                (parsed.scheme != "https" and not (
                    parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
                ))):
            raise HLLBackendConfigError("Use HTTPS or a local loopback URL for the CRCON admin API")
        url = f"{self.panel_url}/{endpoint.lstrip('/')}"

        def do_request() -> tuple[int, Any]:
            response = requests.request(method, url, headers=headers, json=payload, timeout=15, allow_redirects=False)
            body = response.text or ""
            if not body.strip():
                return response.status_code, None
            try:
                return response.status_code, response.json()
            except json.JSONDecodeError:
                return response.status_code, body

        try:
            return await asyncio.to_thread(do_request)
        except requests.RequestException as exc:
            raise HLLBackendError(str(exc)) from exc

    async def resolve_player_id_by_name(self, player_name: str) -> str | None:
        if not player_name.strip():
            return None
        result = await self._call("get_players_history", {
            "player_name": player_name.strip(), "exact_name_match": True, "page_size": 2})
        records = result.get("players") if isinstance(result, dict) else result
        if not isinstance(records, list) or len(records) != 1:
            return None
        record = records[0]
        if isinstance(record, dict) and record.get("player_id"):
            return str(record["player_id"])
        return None

    async def get_connected_player_count(self) -> int:
        players = await self._call("get_players")
        if isinstance(players, dict):
            players = players.get("players")
        if not isinstance(players, list) or any(
            not isinstance(player, dict) or not player.get("player_id") for player in players
        ):
            raise HLLBackendError("Invalid CRCON player roster")
        return len(players)

    async def get_mapvote_game_state(self) -> dict[str, Any]:
        state = await self._call("get_gamestate")
        if not isinstance(state, dict):
            raise HLLBackendError("Invalid CRCON game state")
        return state

    async def get_mapvote_logs(self) -> list[dict[str, Any]]:
        result = await self._call("get_recent_logs")
        if not isinstance(result, dict) or not isinstance(result.get("logs"), list):
            raise HLLBackendError("Invalid CRCON logs")
        return [row for row in result["logs"] if isinstance(row, dict)]

    async def set_mapvote_rotation(self, map_ids: list[str]) -> dict[str, Any]:
        if not map_ids:
            raise HLLBackendError("Cannot clear the rotation")
        return await self._write("set_map_rotation", map_names=map_ids)

    async def set_mapvote_next_map(self, map_id: str) -> dict[str, Any]:
        # CRCON has no separate set-next-map command. Never truncate the rotation.
        layer = await self._call("get_next_map")
        if (not map_id.strip() or map_id.strip().casefold() == "unknown"
                or not isinstance(layer, dict) or layer.get("id") != map_id):
            raise HLLBackendError(f"CRCON has not confirmed {map_id} as next map")
        return {"success": True, "result": map_id, "_provider": self.provider}

    async def send_mapvote_message_to_all(self, message: str) -> dict[str, Any]:
        return await self._write("message_all_players", message=message)

    async def get_available_maps(self) -> list[dict[str, Any]]:
        layers = await self._call("get_maps")
        if not isinstance(layers, list):
            raise HLLBackendError("Invalid CRCON map list")
        items = []
        for layer in layers:
            if not isinstance(layer, dict) or not layer.get("id"):
                continue
            base = layer.get("map") or {}
            items.append({"mapRconName": layer["id"],
                          "mapFriendlyName": base.get("pretty_name") or layer.get("pretty_name") or layer["id"],
                          "gameMode": str(layer.get("game_mode") or "").title(),
                          "timeOfDay": str(layer.get("environment") or "").title(),
                          "faction1": (base.get("allies") or {}).get("name"),
                          "faction2": (base.get("axis") or {}).get("name")})
        return items

    async def change_map(self, map_rcon_name: str) -> dict[str, Any]:
        return await self._write("set_map", map_name=map_rcon_name)

    @staticmethod
    def _sectors(layer_id, rows):
        if not isinstance(rows, list) or len(rows) != 5 or not all(
            isinstance(row, list) and all(isinstance(name, str) for name in row) for row in rows
        ):
            raise HLLBackendError("Invalid objective rows")
        return {"mapRconName": layer_id, "variants": [layer_id], "sectors": [
            {"sector": f"Sector_{i}", "objectives": [{"name": name} for name in row]}
            for i, row in enumerate(rows, 1)]}

    async def get_all_sector_options(self) -> list[dict[str, Any]]:
        layers = await self._call("get_maps?include=objectives")
        if not isinstance(layers, list):
            raise HLLBackendError("Invalid CRCON sector catalogue")
        return [self._sectors(layer["id"], layer["map"]["objectives"]) for layer in layers
                if isinstance(layer, dict) and layer.get("id")
                and len((layer.get("map") or {}).get("objectives") or []) == 5]

    async def get_sector_options(self) -> dict[str, Any]:
        layer = await self._call("get_map")
        if not isinstance(layer, dict) or not layer.get("id"):
            raise HLLBackendError("No current CRCON map")
        return self._sectors(layer["id"], await self._call("get_objective_rows"))

    async def set_sector_layout(self, map_rcon_name: str, sectors: list[str]) -> dict[str, Any]:
        if len(sectors) != 5:
            raise HLLBackendError("Five sectors required")
        current = await self._call("get_map")
        if not isinstance(current, dict) or current.get("id") != map_rcon_name:
            raise HLLBackendError("Map changed before layout could be applied")
        selected = await self._call("set_game_layout", {
            "objectives": [None if x == "RANDOM" else x for x in sectors]})
        if not isinstance(selected, list) or len(selected) != 5:
            raise HLLBackendError("Layout sent. Check the in-game objectives before retrying because CRCON returned no sector list.")
        if any(wanted != "RANDOM" and wanted != actual for wanted, actual in zip(sectors, selected)):
            raise HLLBackendError(f"CRCON returned Sector 3 {selected[2]!r}, requested {sectors[2]!r}. Check the in-game map.")
        logger.info("CRCON set_game_layout returned map=%s sector_3=%s", map_rcon_name, selected[2])
        return {"success": True, "appliedObjectives": selected}

    async def _admin_role(self, player_id: str) -> str | None:
        admins = await self._call("get_admin_ids")
        if not isinstance(admins, list) or not player_id.strip():
            raise HLLBackendError("Cannot verify existing game admin roles")
        for admin in admins:
            if not isinstance(admin, dict) or not admin.get("player_id") or not admin.get("role"):
                raise HLLBackendError("Invalid CRCON admin list")
            if str(admin["player_id"]) == player_id:
                return str(admin["role"])
        return None

    async def grant_admin_cam(self, player_id: str, player_name: str) -> None:
        if await self._admin_role(player_id):
            raise HLLBackendError("Player already has game admin access. Existing role left unchanged.")
        await self._write("add_admin", player_id=player_id, role=ADMIN_CAM_ROLE, description=player_name)

    async def revoke_admin_cam(self, player_id: str) -> None:
        role = await self._admin_role(player_id)
        if role and role.casefold() == ADMIN_CAM_ROLE.casefold():
            await self._write("remove_admin", player_id=player_id)


_shared_clients: dict[str, CRCONBackendClient] = {}


def get_hll_backend_client(server_name: str | None = None) -> CRCONBackendClient:
    name = server_name or get_hll_backend_default_server_name()
    if name not in _shared_clients:
        try:
            config = get_hll_backend_server_config(name)
        except KeyError as exc:
            raise HLLBackendConfigError(f"No CRCON server configured for {name}") from exc
        _shared_clients[name] = CRCONBackendClient(config)
    return _shared_clients[name]
