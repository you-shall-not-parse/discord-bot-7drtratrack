from __future__ import annotations

import os
from typing import Any


from config.common import CRCON_PANEL_URL

HLL_BACKEND_DEFAULT_SERVER = "server_2"
HLL_BACKEND_SERVERS: dict[str, dict[str, Any]] = {
    "server_2": {
        "crcon": {
            "panel_url": CRCON_PANEL_URL,
            "api_key_env": "CRCON_API_KEY",
        },
    },
}


def get_hll_backend_server_config(server_name: str | None = None) -> dict[str, Any]:
    selected_name = (server_name or HLL_BACKEND_DEFAULT_SERVER).strip() or HLL_BACKEND_DEFAULT_SERVER
    try:
        return HLL_BACKEND_SERVERS[selected_name]
    except KeyError as exc:
        raise KeyError(f"Unknown HLL backend server configuration: {selected_name}") from exc


def get_hll_backend_default_server_name() -> str:
    return HLL_BACKEND_DEFAULT_SERVER


def get_hll_backend_status(server_name: str | None = None) -> dict[str, Any]:
    selected_name = (server_name or HLL_BACKEND_DEFAULT_SERVER).strip() or HLL_BACKEND_DEFAULT_SERVER
    server_config = get_hll_backend_server_config(selected_name)
    crcon = server_config["crcon"]
    key = crcon["api_key_env"]
    return {
        "provider": "crcon",
        "server_name": selected_name,
        "server_exists": True,
        "panel_url": crcon["panel_url"],
        "api_key_env": key,
        "api_key_present": bool(os.getenv(key, "").strip()),
    }


def configured_servers(options: dict[str, str]) -> dict[str, str]:
    return {name: label for name, label in options.items() if name in HLL_BACKEND_SERVERS}


def bifrost_stats_host(host: str) -> bool:
    host = host.casefold().rstrip(".")
    return any(host == domain or host.endswith("." + domain)
               for domain in ("bifrostgaming.com", "bifroststats.com"))


def retired_stats_host(host: str) -> bool:
    """Prevent saved raid and War Diary links from polling retired services."""
    host = host.casefold().rstrip(".")
    return bifrost_stats_host(host) or host == "rmcevents-stats.hlladmin.com" or host.endswith(".rmcevents-stats.hlladmin.com")
