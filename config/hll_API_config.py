from __future__ import annotations

import os
from typing import Any


from config.common import CRCON_PANEL_URL

# Existing deployments keep their provider until explicitly migrated.
HLL_BACKEND_PROVIDER = os.getenv("HLL_BACKEND_PROVIDER", "bifrost").strip().lower()
HLL_BACKEND_DEFAULT_SERVER = "server_2"

BIFROST_OAUTH_URL = os.getenv("BIFROST_OAUTH_URL", "https://api.dev.bifrostgaming.com/v1/oauth/token").strip()
BIFROST_GRAPHQL_URL = os.getenv("BIFROST_GRAPHQL_URL", "https://api.dev.bifrostgaming.com/v1/graphql").strip()
BIFROST_CLIENT_ID_ENV = "BIFROST_CLIENT_ID"
BIFROST_CLIENT_SECRET_ENV = "BIFROST_CLIENT_SECRET"

HLL_BACKEND_SERVERS: dict[str, dict[str, Any]] = {
    "server_2": {
        "crcon": {
            "panel_url": CRCON_PANEL_URL,
            "api_key_env": "CRCON_API_KEY",
        },
        "bifrost": {
            "server_id": os.getenv("BIFROST_SERVER_ID2", "").strip(),
            "server_id_env": "BIFROST_SERVER_ID2",
            "game_type": os.getenv("BIFROST_GAME_TYPE", "HLL").strip() or "HLL",
            "oauth_url": "https://api.dev.bifrostgaming.com/v1/oauth/token",
            "graphql_url": "https://api.dev.bifrostgaming.com/v1/graphql",
        },
    },
    "hllv": {
        "bifrost": {
            "server_id": (
                os.getenv("BIFROST_HLLV_SERVER_ID", "").strip()
                or os.getenv("BIFROST_SERVER_ID3", "").strip()
            ),
            "server_id_env": "BIFROST_HLLV_SERVER_ID",
            "game_type": "HLLV",
            # Keep HLLV on the Guild OAuth v1 endpoints even when an older
            # deployment still has legacy global Bifrost URLs in .env.
            "oauth_url": "https://api.dev.bifrostgaming.com/v1/oauth/token",
            "graphql_url": "https://api.dev.bifrostgaming.com/v1/graphql",
        },
    },
}


def get_hll_backend_provider() -> str:
    return HLL_BACKEND_PROVIDER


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
    provider = get_hll_backend_provider()

    status: dict[str, Any] = {
        "provider": provider,
        "server_name": selected_name,
        "server_exists": True,
    }

    if provider == "crcon":
        crcon_config = server_config.get("crcon") or {}
        api_key_env = str(crcon_config.get("api_key_env") or "CRCON_API_KEY")
        status.update(
            {
                "panel_url": str(crcon_config.get("panel_url") or "").strip(),
                "api_key_env": api_key_env,
                "api_key_present": bool(os.getenv(api_key_env, "").strip()),
            }
        )
        return status

    if provider == "bifrost":
        bifrost_config = server_config.get("bifrost") or {}
        client_id = os.getenv(BIFROST_CLIENT_ID_ENV, "").strip()
        client_secret = os.getenv(BIFROST_CLIENT_SECRET_ENV, "").strip()
        status.update(
            {
                "oauth_url": str(bifrost_config.get("oauth_url") or BIFROST_OAUTH_URL),
                "graphql_url": str(bifrost_config.get("graphql_url") or BIFROST_GRAPHQL_URL),
                "client_id_env": BIFROST_CLIENT_ID_ENV,
                "client_secret_env": BIFROST_CLIENT_SECRET_ENV,
                "client_id_present": bool(client_id),
                "client_secret_present": bool(client_secret),
                "server_id": str(bifrost_config.get("server_id") or "").strip(),
                "server_id_env": str(bifrost_config.get("server_id_env") or "BIFROST_SERVER_ID"),
                "game_type": str(bifrost_config.get("game_type") or "HLL").strip() or "HLL",
            }
        )
        return status

    status["error"] = f"Unsupported HLL backend provider: {provider}"
    return status

def configured_servers(options: dict[str, str]) -> dict[str, str]:
    """Keep legacy state readable while exposing only the selected provider's servers."""
    return {name: label for name, label in options.items()
            if get_hll_backend_provider() in HLL_BACKEND_SERVERS.get(name, {})}
