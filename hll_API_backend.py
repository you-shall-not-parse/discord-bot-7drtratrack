from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import time
import urllib.parse
from datetime import datetime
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
        self.api_key_env = str(crcon_config.get("api_key_env") or "CRCON_API_KEY")

    def _api_key(self) -> str:
        return os.getenv(self.api_key_env, "").strip()

    async def send_server_broadcast(self, message: str) -> dict[str, Any]:
        raise HLLBackendConfigError("The broadcast kill feed requires the Bifrost backend")

    async def get_killfeed_logs(self) -> list[dict[str, Any]]:
        raise HLLBackendConfigError("The broadcast kill feed requires the Bifrost backend")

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
        url = f"{self.panel_url}/{endpoint.lstrip('/')}"

        def do_request() -> tuple[int, Any]:
            response = requests.request(method, url, headers=headers, json=payload, timeout=15)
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
        endpoint = f"get_players_history?player_name={urllib.parse.quote(player_name, safe='')}&page_size=1"
        status, payload = await self._request("GET", endpoint)
        if status >= 400:
            raise HLLBackendError(_extract_error_message(payload))
        if not isinstance(payload, dict) or payload.get("failed") or payload.get("error"):
            return None
        return _extract_first_player_id(payload.get("result", payload))

    async def get_mapvote_game_state(self) -> dict[str, Any] | None:
        status, payload = await self._request("GET", "get_gamestate")
        if status >= 400:
            raise HLLBackendError(_extract_error_message(payload))
        if not isinstance(payload, dict) or payload.get("failed") or payload.get("error"):
            return None
        result = payload.get("result")
        return result if isinstance(result, dict) else None

    async def get_mapvote_logs(self) -> list[dict[str, Any]]:
        status, payload = await self._request("GET", "get_recent_logs")
        if status >= 400:
            raise HLLBackendError(_extract_error_message(payload))
        if not isinstance(payload, dict) or payload.get("failed") or payload.get("error"):
            return []
        result = payload.get("result")
        logs = result.get("logs") if isinstance(result, dict) else None
        return [item for item in logs if isinstance(item, dict)] if isinstance(logs, list) else []

    async def set_mapvote_rotation(self, map_ids: list[str]) -> dict[str, Any]:
        status, payload = await self._request("POST", "set_map_rotation", {"map_names": map_ids})
        if status >= 400:
            raise HLLBackendError(_extract_error_message(payload))
        if isinstance(payload, dict):
            payload.setdefault("_http_status", status)
            payload.setdefault("_provider", self.provider)
            return payload
        return {"success": True, "result": payload, "_http_status": status, "_provider": self.provider}

    async def set_mapvote_next_map(self, map_id: str) -> dict[str, Any]:
        return await self.set_mapvote_rotation([map_id])

    async def send_mapvote_message_to_all(self, message: str) -> dict[str, Any]:
        payload = {"message": message}
        status, response_payload = await self._request("POST", "message_all_players", payload)
        if status >= 400 and status not in (404, 405):
            raise HLLBackendError(_extract_error_message(response_payload))

        unsupported = status in (404, 405)
        if isinstance(response_payload, dict):
            response_blob = json.dumps(response_payload, default=str).casefold()
            if "not found" in response_blob or "unknown endpoint" in response_blob or "no route" in response_blob:
                unsupported = True

        if unsupported:
            fallback_status, fallback_payload = await self._request("POST", "server_broadcast", payload)
            if fallback_status >= 400:
                raise HLLBackendError(_extract_error_message(fallback_payload))
            if isinstance(fallback_payload, dict):
                fallback_payload.setdefault("_http_status", fallback_status)
                fallback_payload.setdefault("_provider", self.provider)
                return fallback_payload
            return {"success": True, "result": fallback_payload, "_http_status": fallback_status, "_provider": self.provider}

        if isinstance(response_payload, dict):
            response_payload.setdefault("_http_status", status)
            response_payload.setdefault("_provider", self.provider)
            return response_payload
        return {"success": True, "result": response_payload, "_http_status": status, "_provider": self.provider}

    async def get_available_maps(self) -> list[dict[str, Any]]:
        raise HLLBackendConfigError("Map catalogue requests are only supported by the Bifrost backend")

    async def change_map(self, map_rcon_name: str) -> dict[str, Any]:
        raise HLLBackendConfigError("Immediate map changes are only supported by the Bifrost backend")

    async def get_all_sector_options(self) -> list[dict[str, Any]]:
        raise HLLBackendConfigError("Sector options require the Bifrost backend")

    async def get_sector_options(self) -> dict[str, Any]:
        raise HLLBackendConfigError("Sector options require the Bifrost backend")

    async def set_sector_layout(self, map_rcon_name: str, sectors: list[str]) -> dict[str, Any]:
        raise HLLBackendConfigError("Sector layouts require the Bifrost backend")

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

    async def grant_admin_cam(self, player_id: str, player_name: str) -> None:
        quoted_role = urllib.parse.quote(ADMIN_CAM_ROLE, safe="")
        endpoint = f"add_admin?role={quoted_role}"
        payload = {
            "player_id": player_id,
            "role": ADMIN_CAM_ROLE,
            "description": player_name,
        }
        status, response_payload = await self._request("POST", endpoint, payload)
        if status >= 400:
            raise HLLBackendError(_extract_error_message(response_payload))

    async def revoke_admin_cam(self, player_id: str) -> None:
        endpoint = f"remove_admin?player_id={urllib.parse.quote(player_id, safe='')}"
        status, response_payload = await self._request("POST", endpoint, {"player_id": player_id})
        if status >= 400:
            raise HLLBackendError(_extract_error_message(response_payload))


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
        client: HLLBackendClient = CRCONBackendClient(server_config)
    elif provider == "bifrost":
        client = BifrostBackendClient(server_config)
    else:
        raise HLLBackendConfigError(f"Unsupported HLL backend provider: {provider}")

    _shared_clients[cache_key] = client
    return client
