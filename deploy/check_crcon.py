"""Exercise the 7DR CRCON client with GETs only. No Discord connection or config edits."""
import asyncio
import getpass
import os
from pathlib import Path
import sys
from zipfile import ZipFile


def package(target):
    root = Path(__file__).resolve().parents[1]
    with ZipFile(target, "x") as z:
        z.write(__file__, "__main__.py")
        for name in ("config/__init__.py", "config/common.py", "config/hll_API_config.py",
                     "data_paths.py", "hll_API_backend.py"):
            z.write(root / name, name)


async def check():
    os.environ["BOT_DATA_DIR"] = str(Path.cwd())
    if not sys.argv[0].endswith(".pyz"):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from hll_API_backend import CRCONBackendClient

    class Reader(CRCONBackendClient):
        async def _request(self, method, endpoint, payload=None):
            if method != "GET" or not endpoint.startswith("get_") or payload is not None:
                raise RuntimeError("Read-only check")
            status, data = await super()._request(method, endpoint)
            print(f"  {endpoint} HTTP {status}")
            return status, data

    if not os.getenv("CRCON_API_KEY"):
        if not sys.stdin.isatty():
            sys.exit("Run interactively to enter the API key.")
        os.environ["CRCON_API_KEY"] = getpass.getpass("7DRBOT API key (hidden): ").strip()
    client = Reader({"crcon": {"panel_url": "http://127.0.0.1:8090/api"}})
    errors = []
    warnings = []
    for label, fetch in [
        ("game state", client.get_mapvote_game_state),
        ("connected players", client.get_connected_player_count),
        ("killfeed", client.get_killfeed_logs),
        ("VIPs", lambda: client._call("get_vip_ids")),
        ("admin roles", lambda: client._call("get_admin_ids")),
        ("maps", client.get_available_maps),
        ("map objectives", client.get_all_sector_options),
        ("current map", client.get_sector_options),
        ("next map", lambda: client._call("get_next_map")),
        ("rotation", lambda: client._call("get_map_rotation")),
        ("sequence", lambda: client._call("get_map_sequence")),
        ("shuffle", lambda: client._call("get_map_shuffle_enabled")),
    ]:
        try:
            result = await fetch()
            if label == "game state":
                team_count = int(result["num_allied_players"]) + int(result["num_axis_players"])
                float(result["time_remaining"])
                detail = f"{result['current_map']['id']}, team count={team_count}"
            elif label == "connected players":
                detail = result
            elif label == "current map":
                choices = [item["name"] for item in result["sectors"][2]["objectives"]]
                detail = f"{result['mapRconName']}, Sector 3={choices}"
            elif label == "next map":
                detail = result["id"]
                if not detail or str(detail).strip().casefold() in {"", "unknown"}:
                    warnings.append("Next map unconfirmed. Check the game sequence before enabling map voting.")
                    print("WARN next map: unconfirmed")
                    continue
            elif label in ("rotation", "sequence"):
                ids = [layer["id"] for layer in result["maps"]]
                detail = f"{len(ids)} layers"
                if not ids:
                    warnings.append(f"Empty {label}")
                elif label == "sequence":
                    index = int(result["current_index"])
                    if 0 <= index < len(ids):
                        detail += f", current={ids[index]}, candidate={ids[(index + 1) % len(ids)]}"
                    else:
                        warnings.append("No valid current sequence index")
            elif label == "shuffle":
                if not isinstance(result, bool):
                    raise ValueError("Expected shuffle setting")
                detail = "enabled" if result else "disabled"
            else:
                if not isinstance(result, list):
                    raise ValueError("Expected list")
                if label in ("VIPs", "admin roles") and any(not r.get("player_id") for r in result):
                    raise ValueError("Missing ID")
                if label in ("maps", "map objectives") and not result:
                    raise ValueError("Empty catalogue")
                detail = len(result)
                if label == "killfeed":
                    kills = [r for r in result if r["action"] == "KILL"]
                    detail = f"{len(result)} events, {len(kills)} kills"
                    if any(not r["data"]["killer_id"] for r in kills):
                        raise ValueError("Missing killer ID")
            print(f"OK {label}: {detail}")
        except Exception as exc:
            errors.append(label)
            print(f"CHECK {label}: {type(exc).__name__}")
    for warning in warnings:
        print("WARN", warning)
    if errors:
        sys.exit("Review failed checks before switching providers.")
    if warnings:
        print("Read requests completed with warnings. No game commands were sent.")
        return
    print("Read-only checks passed. No game commands were sent.")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--package":
        package(sys.argv[2])
    else:
        asyncio.run(check())
