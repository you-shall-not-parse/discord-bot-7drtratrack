from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import time
import urllib.parse
from datetime import datetime, timezone
from typing import Any, Protocol

import requests

from config.hll_API_config import (
    BIFROST_CLIENT_ID_ENV,
    BIFROST_CLIENT_SECRET_ENV,
    BIFROST_GRAPHQL_URL,
    BIFROST_OAUTH_URL,
    get_hll_backend_default_server_name,
    get_hll_backend_provider,
    get_hll_backend_server_config,
)


logger = logging.getLogger("HLLBackend")
ADMIN_CAM_ROLE = "Spectator"


class HLLBackendError(RuntimeError):
    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class HLLBackendConfigError(HLLBackendError):
    pass


class HLLBackendClient(Protocol):
    provider: str

    async def resolve_player_id_by_name(self, player_name: str) -> str | None:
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

    async def add_guild_member(
        self,
        player_id: str,
        player_name: str,
        *,
        platform: str = "PC",
    ) -> None:
        ...

    async def remove_guild_member(self, player_id: str) -> None:
        ...

    async def grant_admin_cam(self, player_id: str, player_name: str) -> None:
        ...

    async def revoke_admin_cam(self, player_id: str) -> None:
        ...


def _extract_first_player_id(data: Any) -> str | None:
    if isinstance(data, dict):
        if "player_id" in data and data["player_id"] is not None:
            return str(data["player_id"])
        for value in data.values():
            found = _extract_first_player_id(value)
            if found:
                return found
        return None
    if isinstance(data, list):
        for item in data:
            found = _extract_first_player_id(item)
            if found:
                return found
    return None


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


def _extract_retry_after_seconds(payload: Any) -> float | None:
    if not isinstance(payload, dict):
        return None

    for key in ("retryAfter", "retry_after"):
        if payload.get(key) is not None:
            try:
                return max(0.0, float(payload[key]))
            except (TypeError, ValueError):
                pass

    # Endpoint-level failures can return only a human-readable error string.
    for key in ("error", "message"):
        message = payload.get(key)
        if isinstance(message, str) and "rate limit" in message.casefold():
            match = re.search(r"\bwait\s+(\d+(?:\.\d+)?)\s*seconds?\b", message, re.IGNORECASE)
            if match:
                return float(match.group(1))

    errors = payload.get("errors")
    if not isinstance(errors, list):
        return None

    for item in errors:
        if not isinstance(item, dict):
            continue
        extensions = item.get("extensions")
        if not isinstance(extensions, dict):
            continue
        retry_after = extensions.get("retryAfter")
        if retry_after is None:
            continue
        try:
            return max(0.0, float(retry_after))
        except (TypeError, ValueError):
            continue

    return None


def _parse_response_payload(response: requests.Response) -> Any:
    body = response.text or ""
    if not body.strip():
        return None
    try:
        return response.json()
    except json.JSONDecodeError:
        return body


def _iso_to_timestamp_ms(value: str | None) -> int:
    raw_value = str(value or "").strip()
    if not raw_value:
        return 0
    try:
        return int(datetime.fromisoformat(raw_value.replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return 0


def _bifrost_auth_rejection(status_code: int, payload: Any) -> str | None:
    if status_code == 401:
        return _extract_error_message(payload)
    if not isinstance(payload, dict):
        return None
    operation_results = payload.get("data")
    if isinstance(operation_results, dict):
        # Never replay a mutation if any operation may already have succeeded.
        if any(value is not None and (not isinstance(value, dict) or value.get("success") is not False)
               for value in operation_results.values()):
            return None
    candidates = [payload]
    if isinstance(payload.get("errors"), list):
        candidates.extend(item for item in payload["errors"] if isinstance(item, dict))
    if isinstance(operation_results, dict):
        candidates.extend(value for value in operation_results.values() if isinstance(value, dict))
    for item in candidates:
        message = _extract_error_message(item)
        extensions = item.get("extensions")
        code = extensions.get("code") if isinstance(extensions, dict) else None
        lowered = message.casefold()
        if code == "UNAUTHENTICATED" or any(text in lowered for text in (
            "no access token provided", "invalid access token", "access token expired",
            "access token has expired", "jwt expired",
        )):
            return message
    return None


def _infer_rotation_game_mode(map_id: str) -> str:
    normalized = str(map_id or "").strip().casefold()
    if "offensive" in normalized:
        return "Offensive"
    if "control" in normalized:
        return "Control"
    if "skirmish" in normalized:
        return "Skirmish"
    return "Warfare"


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

    async def grant_vip_until(self, player_id: str, player_name: str, expires_at: float) -> None:
        if not player_id.strip() or not player_name.strip() or not math.isfinite(expires_at):
            raise HLLBackendError("Invalid VIP reward")
        if expires_at <= time.time():
            return
        async with self._vip_lock:
            vips = await self._call("get_vip_ids")
            if not isinstance(vips, list) or any(not isinstance(v, dict) or not v.get("player_id") for v in vips):
                raise HLLBackendError("Invalid CRCON VIP list")
            for vip in vips:
                if str(vip["player_id"]) != player_id:
                    continue
                expiry = vip.get("vip_expiration")
                if not expiry:
                    return
                try:
                    current = datetime.fromisoformat(str(expiry).replace("Z", "+00:00"))
                except ValueError as exc:
                    raise HLLBackendError("Unrecognised VIP expiry, leaving unchanged") from exc
                if current.tzinfo is None:
                    current = current.replace(tzinfo=timezone.utc)
                if current >= datetime.fromtimestamp(expires_at, timezone.utc):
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

    async def add_guild_member(
        self,
        player_id: str,
        player_name: str,
        *,
        platform: str = "PC",
    ) -> None:
        raise HLLBackendConfigError("Guild member sync is only supported by the Bifrost backend")

    async def remove_guild_member(self, player_id: str) -> None:
        raise HLLBackendConfigError("Guild member sync is only supported by the Bifrost backend")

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


class BifrostBackendClient:
    provider = "bifrost"
    max_rate_limit_retries = 3
    max_inline_retry_seconds = 5

    def __init__(self, server_config: dict[str, Any]) -> None:
        bifrost_server = server_config.get("bifrost") or {}
        self.server_id = str(bifrost_server.get("server_id") or "").strip()
        self.server_id_env = str(bifrost_server.get("server_id_env") or "BIFROST_SERVER_ID")
        self.game_type = str(bifrost_server.get("game_type") or "HLL").strip() or "HLL"
        self.oauth_url = str(bifrost_server.get("oauth_url") or BIFROST_OAUTH_URL).strip()
        self.graphql_url = str(bifrost_server.get("graphql_url") or BIFROST_GRAPHQL_URL).strip()
        self.client_id_env = BIFROST_CLIENT_ID_ENV
        self.client_secret_env = BIFROST_CLIENT_SECRET_ENV
        self._access_token: str | None = None
        self._access_token_expires_at = 0.0
        self._token_lock = asyncio.Lock()
        self._live_players: list[dict[str, Any]] = []
        self._live_players_fetched_at = 0.0
        self._logs_lock = asyncio.Lock()
        self._logs_cache: list[dict[str, Any]] = []
        self._logs_fetched_at: float | None = None
        self._raw_logs_lock = asyncio.Lock()
        self._raw_logs_cache: list[dict[str, Any]] = []
        self._raw_logs_fetched_at: float | None = None

        if not self.server_id:
            raise HLLBackendConfigError(
                f"{self.server_id_env} is not configured for the selected Bifrost server"
            )

    def _client_credentials(self) -> tuple[str, str]:
        client_id = os.getenv(self.client_id_env, "").strip()
        client_secret = os.getenv(self.client_secret_env, "").strip()
        if not client_id or not client_secret:
            raise HLLBackendConfigError(
                f"{self.client_id_env} and {self.client_secret_env} are required for the selected HLL backend"
            )
        return client_id, client_secret

    async def _get_access_token(self) -> str:
        now = time.time()
        if self._access_token and now < self._access_token_expires_at - 60:
            return self._access_token

        async with self._token_lock:
            now = time.time()
            if self._access_token and now < self._access_token_expires_at - 60:
                return self._access_token

            client_id, client_secret = self._client_credentials()

            def do_request() -> tuple[int, Any]:
                response = requests.post(
                    self.oauth_url,
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                    data={
                        "grant_type": "client_credentials",
                        "client_id": client_id,
                        "client_secret": client_secret,
                    },
                    timeout=15,
                    allow_redirects=False,
                )
                return response.status_code, _parse_response_payload(response)

            payload: Any = None
            for attempt in range(1, self.max_rate_limit_retries + 1):
                try:
                    status_code, payload = await asyncio.to_thread(do_request)
                except requests.RequestException as exc:
                    raise HLLBackendError(f"Failed to fetch Bifrost access token: {exc}") from exc

                if status_code == 429:
                    retry_after = _extract_retry_after_seconds(payload)
                    if retry_after is None or retry_after > self.max_inline_retry_seconds or attempt >= self.max_rate_limit_retries:
                        raise HLLBackendError(
                            f"Bifrost OAuth rate limited: {_extract_error_message(payload)}",
                            retry_after=retry_after,
                        )
                    logger.warning(
                        "bifrost_oauth_rate_limited retry_after=%s attempt=%s",
                        retry_after,
                        attempt,
                    )
                    await asyncio.sleep(retry_after)
                    continue

                if status_code >= 300:
                    raise HLLBackendError(f"Failed to fetch Bifrost access token: {_extract_error_message(payload)}")

                if not isinstance(payload, dict):
                    raise HLLBackendError("Bifrost token response returned an unexpected payload")
                break

            access_token = str(payload.get("access_token") or "").strip()
            expires_in = int(payload.get("expires_in") or 3600)
            if not access_token:
                raise HLLBackendError("Bifrost token response did not include an access token")

            self._access_token = access_token
            self._access_token_expires_at = time.time() + expires_in
            return access_token

    async def _graphql(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        def do_request(access_token: str) -> tuple[int, Any]:
            response = requests.post(
                self.graphql_url,
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "application/json",
                },
                json={"query": query, "variables": variables},
                timeout=20,
                allow_redirects=False,
            )
            return response.status_code, _parse_response_payload(response)

        payload: Any = None
        refreshed_expired_token = False
        # Reserve one extra attempt for an explicit pre-execution auth rejection.
        for attempt in range(1, self.max_rate_limit_retries + 2):
            access_token = await self._get_access_token()
            try:
                status_code, payload = await asyncio.to_thread(do_request, access_token)
            except requests.RequestException as exc:
                raise HLLBackendError(f"Bifrost request failed: {exc}") from exc

            # GraphQL can return explicit token rejections with HTTP 200 or
            # endpoint-level success:false. Replay only rejected operations.
            auth_error = _bifrost_auth_rejection(status_code, payload)
            if auth_error is not None:
                if not refreshed_expired_token:
                    logger.warning(
                        "bifrost_graphql_auth_rejected http_status=%s graphql_host=%s refreshing_access_token",
                        status_code, urllib.parse.urlparse(self.graphql_url).netloc,
                    )
                    # A concurrent request may already have refreshed it.
                    if self._access_token == access_token:
                        self._access_token = None
                        self._access_token_expires_at = 0.0
                    refreshed_expired_token = True
                    continue
                raise HLLBackendError(
                    f"Bifrost authentication rejected the replacement token "
                    f"(HTTP {status_code}, host {urllib.parse.urlparse(self.graphql_url).netloc}): {auth_error}"
                )

            if status_code == 429:
                retry_after = _extract_retry_after_seconds(payload)
                if retry_after is None or retry_after > self.max_inline_retry_seconds or attempt >= self.max_rate_limit_retries:
                    raise HLLBackendError(
                        f"Bifrost rate limited: {_extract_error_message(payload)}",
                        retry_after=retry_after,
                    )
                logger.warning(
                    "bifrost_graphql_rate_limited retry_after=%s attempt=%s",
                    retry_after,
                    attempt,
                )
                await asyncio.sleep(retry_after)
                continue

            if status_code >= 300:
                raise HLLBackendError(
                    f"Bifrost HTTP {status_code}: {_extract_error_message(payload)}"
                )

            if not isinstance(payload, dict):
                raise HLLBackendError("Bifrost returned an unexpected response payload")
            break

        errors = payload.get("errors")
        if isinstance(errors, list) and errors:
            messages = []
            for item in errors:
                if isinstance(item, dict) and item.get("message"):
                    messages.append(str(item["message"]))
                elif item:
                    messages.append(str(item))
            raise HLLBackendError(
                "; ".join(messages) or "Bifrost returned GraphQL errors",
                retry_after=_extract_retry_after_seconds(payload),
            )

        data = payload.get("data")
        if not isinstance(data, dict):
            raise HLLBackendError("Bifrost returned an unexpected response payload")
        return data

    async def resolve_player_id_by_name(self, player_name: str) -> str | None:
        # guildSearchPlayer requires an existing platform ID, not a player
        # name. Do not issue speculative name queries here: this shared method
        # is used by the normal HLL T17 index and invalid requests can trigger
        # Bifrost's high-error-rate lockout.
        return None

    async def resolve_live_player_id_by_name(self, player_name: str) -> str | None:
        """Resolve an HLLV platform ID from this server's live player roster."""
        if time.time() - self._live_players_fetched_at > 10:
            query = (
                "query GuildGetPlayers($serverId: ID!, $gameType: String) {"
                " guildGetPlayers(serverId: $serverId, gameType: $gameType) {"
                " players { playerId playerName } totalCount timestamp"
                " }"
                "}"
            )
            data = await self._graphql(
                query,
                {
                    "serverId": self.server_id,
                    "gameType": self.game_type,
                },
            )
            payload = data.get("guildGetPlayers") or {}
            players = payload.get("players") if isinstance(payload, dict) else None
            if not isinstance(players, list):
                return None
            self._live_players = [player for player in players if isinstance(player, dict)]
            self._live_players_fetched_at = time.time()

        target = " ".join(str(player_name or "").casefold().split())
        if not target:
            return None

        exact_ids: list[str] = []
        partial_ids: list[str] = []
        for player in self._live_players:
            raw_name = None
            for key in ("player", "playerName", "name", "player.name"):
                if player.get(key):
                    raw_name = player[key]
                    break
            candidate_name = " ".join(str(raw_name or "").casefold().split())

            raw_id = None
            for key in (
                "eos_id",
                "eosId",
                "player.id",
                "player_id",
                "playerId",
                "steam_id_64",
                "steam_id",
            ):
                if player.get(key):
                    raw_id = player[key]
                    break
            candidate_id = str(raw_id or "").strip()
            if not candidate_name or not candidate_id:
                continue

            if candidate_name == target:
                exact_ids.append(candidate_id)
                continue
            if re.search(rf"(?<![a-z0-9]){re.escape(target)}(?![a-z0-9])", candidate_name):
                partial_ids.append(candidate_id)

        unique_exact = list(dict.fromkeys(exact_ids))
        if len(unique_exact) == 1:
            return unique_exact[0]
        unique_partial = list(dict.fromkeys(partial_ids))
        return unique_partial[0] if not unique_exact and len(unique_partial) == 1 else None

    async def get_mapvote_game_state(self) -> dict[str, Any] | None:
        query = (
            "query GuildGetGameState($serverId: ID!, $gameType: String) {"
            " guildGetGameState(serverId: $serverId, gameType: $gameType) {"
            " data timestamp matchTimeRemainingSeconds"
            " team1 { teamName playerCount score faction }"
            " team2 { teamName playerCount score faction }"
            " nextMap nextMapGameMode pendingNextMap"
            " }"
            "}"
        )
        data = await self._graphql(
            query,
            {
                "serverId": self.server_id,
                "gameType": self.game_type,
            },
        )
        payload = data.get("guildGetGameState") or {}
        return payload if isinstance(payload, dict) else None

    async def get_mapvote_logs(self) -> list[dict[str, Any]]:
        # Share the server's 15-second allowance between all log consumers.
        async with self._logs_lock:
            if self._logs_fetched_at is not None and time.monotonic() - self._logs_fetched_at < 15:
                return list(self._logs_cache)
            logs = await self._fetch_logs()
            self._logs_cache = logs
            self._logs_fetched_at = time.monotonic()
            return list(logs)

    async def _fetch_logs(self) -> list[dict[str, Any]]:
        query = (
            "query GuildGetLogs($serverId: ID!, $gameType: String!) {"
            " guildGetLogs(serverId: $serverId, gameType: $gameType) {"
            " success totalCount error timestamp"
            " logs { action timestamp data }"
            " }"
            "}"
        )
        data = await self._graphql(
            query,
            {
                "serverId": self.server_id,
                "gameType": self.game_type,
            },
        )
        payload = data.get("guildGetLogs") or {}
        if not isinstance(payload, dict) or not payload.get("success"):
            raise HLLBackendError(_extract_error_message(payload))
        if payload.get("error"):
            raise HLLBackendError(str(payload["error"]), retry_after=_extract_retry_after_seconds(payload))

        logs = payload.get("logs")
        normalized_logs: list[dict[str, Any]] = []
        if not isinstance(logs, list):
            return normalized_logs

        for item in logs:
            if not isinstance(item, dict):
                continue
            timestamp = str(item.get("timestamp") or "").strip()
            timestamp_ms = _iso_to_timestamp_ms(timestamp)
            normalized_logs.append(
                {
                    "action": str(item.get("action") or item.get("type") or "").strip(),
                    "timestamp": timestamp,
                    "timestamp_ms": timestamp_ms,
                    "id": timestamp_ms,
                    "data": item.get("data"),
                }
            )
        return normalized_logs

    async def get_killfeed_logs(self) -> list[dict[str, Any]]:
        # Raw logs carry the original RCON kill text; processed logs may omit it.
        async with self._raw_logs_lock:
            if self._raw_logs_fetched_at is not None and time.monotonic() - self._raw_logs_fetched_at < 15:
                return list(self._raw_logs_cache)
            request_started = time.monotonic()
            data = await self._graphql(
                "query GuildGetRawLogs($serverId: ID!) {"
                " guildGetRawLogs(serverId: $serverId) {"
                " success error logs { timestamp message }"
                " }"
                "}",
                {"serverId": self.server_id},
            )
            payload = data.get("guildGetRawLogs") or {}
            if not isinstance(payload, dict) or not payload.get("success") or payload.get("error"):
                raise HLLBackendError(_extract_error_message(payload), retry_after=_extract_retry_after_seconds(payload))
            logs = payload.get("logs")
            if not isinstance(logs, list):
                raise HLLBackendError("Bifrost raw logs response did not contain a log list")
            normalized = []
            for item in logs:
                if not isinstance(item, dict):
                    continue
                timestamp = str(item.get("timestamp") or "").strip()
                normalized.append({
                    "timestamp": timestamp,
                    "timestamp_ms": _iso_to_timestamp_ms(timestamp),
                    "data": {"message": item.get("message")},
                })
            self._raw_logs_cache = normalized
            # Space request starts by 15 seconds. Timing from completion can
            # make the next scheduled poll reuse the cache and add a full cycle.
            self._raw_logs_fetched_at = request_started
            return list(normalized)

    async def send_server_broadcast(self, message: str) -> dict[str, Any]:
        message = message.strip()
        if len(message) > 500:
            raise HLLBackendError("Server broadcasts must be at most 500 characters")
        data = await self._graphql(
            "mutation GuildSendBroadcast($input: GuildSendBroadcastInput!) {"
            " guildSendBroadcast(input: $input) { success message broadcast error timestamp }"
            "}",
            {"input": {"serverId": self.server_id, "message": message}},
        )
        payload = data.get("guildSendBroadcast") or {}
        if not isinstance(payload, dict) or not payload.get("success"):
            raise HLLBackendError(_extract_error_message(payload), retry_after=_extract_retry_after_seconds(payload))
        return payload

    async def grant_vip_until(self, player_id: str, player_name: str, expires_at: float) -> None:
        """Ensure VIP lasts until the reward deadline without shortening existing VIP."""
        if not player_id.strip() or not player_name.strip():
            raise HLLBackendError("A platform ID and player name are required for VIP")
        if expires_at <= time.time():
            return
        data = await self._graphql(
            "query GuildGetVips($serverId: ID!) { guildGetVips(serverId: $serverId) {"
            " success error vips { playerId vipExpiresAt vipActive } } }",
            {"serverId": self.server_id},
        )
        payload = data.get("guildGetVips") or {}
        if not isinstance(payload, dict) or not payload.get("success") or payload.get("error"):
            raise HLLBackendError(_extract_error_message(payload), retry_after=_extract_retry_after_seconds(payload))
        if not isinstance(payload.get("vips"), list):
            raise HLLBackendError("Bifrost VIP response did not contain a VIP list")
        for vip in payload["vips"]:
            if not isinstance(vip, dict) or str(vip.get("playerId")) != player_id or vip.get("vipActive") is False:
                continue
            # Leave indefinite or unknown existing expiry untouched, too.
            expiry = vip.get("vipExpiresAt")
            if not expiry:
                return
            existing = _iso_to_timestamp_ms(str(expiry)) / 1000
            if not existing:
                raise HLLBackendError("Could not read existing VIP expiry; reward will be retried")
            if existing >= expires_at:
                return
        remaining = expires_at - time.time()
        if remaining <= 0:
            return
        data = await self._graphql(
            "mutation AddVip($input: GuildAddVipInput!) { guildAddVip(input: $input) { success error timestamp } }",
            {"input": {"serverId": self.server_id, "playerId": player_id,
                       "playerName": player_name, "vipDuration": math.ceil(remaining / 86400)}},
        )
        payload = data.get("guildAddVip") or {}
        if not isinstance(payload, dict) or not payload.get("success") or payload.get("error"):
            raise HLLBackendError(_extract_error_message(payload), retry_after=_extract_retry_after_seconds(payload))

    async def set_mapvote_rotation(self, map_ids: list[str]) -> dict[str, Any]:
        query = (
            "mutation GuildSetServerRotation($serverId: ID!, $rotation: [MapRotationInput!]!, $gameType: String) {"
            " guildSetServerRotation(serverId: $serverId, rotation: $rotation, gameType: $gameType) { success message }"
            "}"
        )
        rotation = [
            {
                "mapName": map_id,
                "gameMode": _infer_rotation_game_mode(map_id),
            }
            for map_id in map_ids
        ]
        data = await self._graphql(
            query,
            {
                "serverId": self.server_id,
                "rotation": rotation,
                "gameType": self.game_type,
            },
        )
        payload = data.get("guildSetServerRotation") or {}
        if not isinstance(payload, dict) or not payload.get("success"):
            raise HLLBackendError(_extract_error_message(payload))
        payload.setdefault("_provider", self.provider)
        return payload

    async def set_mapvote_next_map(self, map_id: str) -> dict[str, Any]:
        query = (
            "mutation GuildSetNextMap($input: GuildSetNextMapInput!) {"
            " guildSetNextMap(input: $input) { success message error timestamp }"
            "}"
        )
        data = await self._graphql(
            query,
            {
                "input": {
                    "serverId": self.server_id,
                    "mapRconName": map_id,
                }
            },
        )
        payload = data.get("guildSetNextMap") or {}
        if not isinstance(payload, dict) or not payload.get("success"):
            raise HLLBackendError(_extract_error_message(payload))
        payload.setdefault("_provider", self.provider)
        return payload

    async def send_mapvote_message_to_all(self, message: str) -> dict[str, Any]:
        query = (
            "mutation GuildSendMessageToAll($input: GuildSendMessageToAllInput!) {"
            " guildSendMessageToAll(input: $input) { success message playersNotified error timestamp }"
            "}"
        )
        data = await self._graphql(
            query,
            {
                "input": {
                    "serverId": self.server_id,
                    "message": message,
                }
            },
        )
        payload = data.get("guildSendMessageToAll") or {}
        if not isinstance(payload, dict) or not payload.get("success") or payload.get("error"):
            raise HLLBackendError(_extract_error_message(payload), retry_after=_extract_retry_after_seconds(payload))
        payload.setdefault("_provider", self.provider)
        return payload

    async def get_available_maps(self) -> list[dict[str, Any]]:
        query = (
            "query GuildGetAllMaps($gameType: String!) {"
            " guildGetAllMaps(gameType: $gameType) {"
            " success totalCount gameType error timestamp"
            " maps {"
            " mapFriendlyName mapRconName gameMode timeOfDay"
            " faction1 faction2 mapImageUrl"
            " }"
            " }"
            "}"
        )
        data = await self._graphql(query, {"gameType": self.game_type})
        payload = data.get("guildGetAllMaps") or {}
        if not isinstance(payload, dict) or not payload.get("success"):
            raise HLLBackendError(_extract_error_message(payload))
        maps = payload.get("maps")
        if not isinstance(maps, list):
            raise HLLBackendError("Bifrost returned an invalid map catalogue")
        return [item for item in maps if isinstance(item, dict)]

    async def get_all_sector_options(self) -> list[dict[str, Any]]:
        query = (
            "query GuildGetAllSectorOptions($gameType: String!) {"
            " guildGetAllSectorOptions(gameType: $gameType) {"
            " success error maps { mapName gameMode variants"
            " sectors { sector objectives { name gameObjectiveName rowIndex } } } } }"
        )
        data = await self._graphql(query, {"gameType": self.game_type})
        payload = data.get("guildGetAllSectorOptions") or {}
        if not payload.get("success") or not isinstance(payload.get("maps"), list):
            raise HLLBackendError(_extract_error_message(payload))
        return payload["maps"]

    async def get_sector_options(self) -> dict[str, Any]:
        query = (
            "query GuildGetSectorOptions($serverId: ID!) {"
            " guildGetSectorOptions(serverId: $serverId) {"
            " success error mapRconName gameMode"
            " sectors { sector objectives { name gameObjectiveName rowIndex } } } }"
        )
        data = await self._graphql(query, {"serverId": self.server_id})
        payload = data.get("guildGetSectorOptions") or {}
        if not payload.get("success") or not payload.get("mapRconName"):
            raise HLLBackendError(_extract_error_message(payload))
        return payload

    async def set_sector_layout(self, map_rcon_name: str, sectors: list[str]) -> dict[str, Any]:
        if len(sectors) != 5 or any(not isinstance(value, str) or not value.strip() for value in sectors):
            raise HLLBackendError("Exactly five sector objectives are required")
        query = (
            "mutation GuildSetSectorLayout($input: GuildSetSectorLayoutInput!) {"
            " guildSetSectorLayout(input: $input) {"
            " success message mapRconName appliedObjectives randomised mapReloaded error timestamp } }"
        )
        data = await self._graphql(query, {"input": {
            "serverId": self.server_id,
            "mapRconName": map_rcon_name,
            "sectors": sectors,
        }})
        payload = data.get("guildSetSectorLayout") or {}
        if not payload.get("success"):
            raise HLLBackendError(_extract_error_message(payload))
        return payload

    async def change_map(self, map_rcon_name: str) -> dict[str, Any]:
        normalized_name = str(map_rcon_name or "").strip()
        if not normalized_name:
            raise HLLBackendError("A map RCON name is required")
        logger.info(
            "bifrost_change_map_start server_id=%s map_rcon_name=%s",
            self.server_id,
            normalized_name,
        )
        query = (
            "mutation GuildChangeMap($input: GuildChangeMapInput!) {"
            " guildChangeMap(input: $input) { success message error timestamp }"
            "}"
        )
        data = await self._graphql(
            query,
            {
                "input": {
                    "serverId": self.server_id,
                    "mapRconName": normalized_name,
                }
            },
        )
        payload = data.get("guildChangeMap") or {}
        if not isinstance(payload, dict) or not payload.get("success"):
            raise HLLBackendError(_extract_error_message(payload))
        payload.setdefault("_provider", self.provider)
        logger.info(
            "bifrost_change_map_success server_id=%s map_rcon_name=%s message=%s",
            self.server_id,
            normalized_name,
            payload.get("message"),
        )
        return payload

    async def add_guild_member(
        self,
        player_id: str,
        player_name: str,
        *,
        platform: str = "PC",
    ) -> None:
        query = (
            "mutation GuildAddMember($input: GuildAddMemberInput!) {"
            " guildAddMember(input: $input) { success message error }"
            "}"
        )
        input_payload = {
            "playerId": player_id,
            "playerName": player_name,
            "platform": platform,
        }
        data = await self._graphql(
            query,
            {
                "input": input_payload
            },
        )
        payload = data.get("guildAddMember") or {}
        if not isinstance(payload, dict) or not payload.get("success"):
            raise HLLBackendError(_extract_error_message(payload))

    async def remove_guild_member(self, player_id: str) -> None:
        query = (
            "mutation GuildRemoveMember($input: GuildRemoveMemberInput!) {"
            " guildRemoveMember(input: $input) { success message error }"
            "}"
        )
        data = await self._graphql(
            query,
            {
                "input": {
                    "playerId": player_id,
                }
            },
        )
        payload = data.get("guildRemoveMember") or {}
        if not isinstance(payload, dict) or not payload.get("success"):
            raise HLLBackendError(_extract_error_message(payload))

    async def grant_admin_cam(self, player_id: str, player_name: str) -> None:
        query = (
            "mutation GuildGrantAdminCam($input: GuildGrantAdminCamInput!) {"
            " guildGrantAdminCam(input: $input) { success message error }"
            "}"
        )
        data = await self._graphql(
            query,
            {
                "input": {
                    "serverId": self.server_id,
                    "playerId": player_id,
                    "playerName": player_name,
                }
            },
        )
        payload = data.get("guildGrantAdminCam") or {}
        if not isinstance(payload, dict) or not payload.get("success"):
            raise HLLBackendError(_extract_error_message(payload))

    async def revoke_admin_cam(self, player_id: str) -> None:
        query = (
            "mutation GuildRevokeAdminCam($input: GuildRevokeAdminCamInput!) {"
            " guildRevokeAdminCam(input: $input) { success message error }"
            "}"
        )
        data = await self._graphql(
            query,
            {
                "input": {
                    "serverId": self.server_id,
                    "playerId": player_id,
                }
            },
        )
        payload = data.get("guildRevokeAdminCam") or {}
        if not isinstance(payload, dict) or not payload.get("success"):
            raise HLLBackendError(_extract_error_message(payload))


_shared_clients: dict[tuple[str, str], HLLBackendClient] = {}


def get_hll_backend_client(server_name: str | None = None) -> HLLBackendClient:
    provider = get_hll_backend_provider()
    server_name = server_name or get_hll_backend_default_server_name()
    cache_key = (provider, server_name)
    cached = _shared_clients.get(cache_key)
    if cached is not None:
        return cached

    server_config = get_hll_backend_server_config(server_name)
    if provider == "crcon":
        if not server_config.get("crcon"):
            raise HLLBackendConfigError(f"No CRCON server configured for {server_name}")
        client: HLLBackendClient = CRCONBackendClient(server_config)
    elif provider == "bifrost":
        client = BifrostBackendClient(server_config)
    else:
        raise HLLBackendConfigError(f"Unsupported HLL backend provider: {provider}")

    _shared_clients[cache_key] = client
    return client
