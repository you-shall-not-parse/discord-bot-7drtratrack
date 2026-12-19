"""Reconcile Basic Trained membership with the public server's CRCON VIP list."""
from __future__ import annotations

import json
import logging
from collections import Counter
from pathlib import Path
from typing import Callable

from data_paths import data_path
from hll_API_backend import HLLBackendClient, HLLBackendError, vip_expiry
from state_io import atomic_json_dump

LOGGER = logging.getLogger(__name__)
ROLE_NAME = "Basic Trained"
GRANT_FILE = Path(data_path("t17_role_vips_state.json"))


def _read_grants() -> dict[str, dict[str, int]]:
    try:
        records = json.loads(GRANT_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(records, dict) or any(
        not isinstance(v, dict) or not isinstance(v.get("member_id"), int)
        or not isinstance(v.get("role_id"), int) for v in records.values()
    ):
        raise ValueError("Invalid Basic Trained VIP records")
    return records


async def sync_role_vips(
    backend: HLLBackendClient,
    role_id: int,
    members: dict[int, tuple[str, str]],
    roster_current: Callable[[], bool],
) -> dict[int, tuple[bool, str]]:
    """Members include unresolved Discord IDs, so a failed lookup is never a departure."""
    grants = _read_grants()
    live = await backend.get_vips()
    if not roster_current():
        raise HLLBackendError("Discord roster incomplete or changed during VIP sync")
    counts = Counter(pid.casefold() for pid, _ in members.values() if pid)
    results: dict[int, tuple[bool, str]] = {}
    added = upgraded = removed = 0

    for member_id, (player_id, name) in members.items():
        key = player_id.casefold()
        if not key:
            results[member_id] = False, "Missing T17 ID. Verify it with /t17_overwrite."
            continue
        if counts[key] > 1:
            results[member_id] = False, "Multiple members share this T17 ID. Check /t17_overwrite."
            continue
        current = live.get(key)
        try:
            expiry = vip_expiry(current) if current else None
            # Adopt existing permanent VIPs only for a unique, current Discord match.
            grants[key] = {"member_id": member_id, "role_id": role_id}
            if current and expiry is None:
                results[member_id] = True, "Permanent CRCON VIP active and linked to Basic Trained."
                continue
            # A timeout can occur after the game has already accepted the grant.
            atomic_json_dump(GRANT_FILE, grants)
            await backend.update_role_vip(
                player_id, current, grant_name=name, roster_current=roster_current,
            )
            if current:
                upgraded += 1
            else:
                added += 1
            results[member_id] = True, "Permanent Basic Trained VIP granted through CRCON."
        except HLLBackendError:
            LOGGER.exception("t17_vip_grant_failed member_id=%s", member_id)
            results[member_id] = False, "CRCON VIP check or grant failed. Automatic retry scheduled."

    # Add a replacement ID before revoking the original. Never use the legacy
    # synced_members list or a name match as evidence of ownership.
    for key, grant in list(grants.items()):
        if key in counts:
            continue
        member_id = grant["member_id"]
        if member_id in members and not results[member_id][0]:
            continue
        current = live.get(key)
        try:
            if grant["role_id"] != role_id:
                raise HLLBackendError("Basic Trained role ID changed, check the previous grants")
            if not current or vip_expiry(current) is not None:
                grants.pop(key)
                continue
            await backend.update_role_vip(
                current["player_id"], current, grant_name=None, roster_current=roster_current,
            )
            grants.pop(key)
            atomic_json_dump(GRANT_FILE, grants)
            removed += 1
            results.setdefault(member_id, (True, "Basic Trained VIP removed through CRCON."))
        except HLLBackendError:
            LOGGER.exception("t17_vip_removal_failed member_id=%s", member_id)
            results[member_id] = False, "CRCON VIP removal failed. Automatic retry scheduled."

    atomic_json_dump(GRANT_FILE, grants)
    LOGGER.info(
        "t17_vip_sync members=%d permanent=%d added=%d upgraded=%d removed=%d issues=%d",
        len(members), sum(results[mid][0] for mid in members), added, upgraded, removed,
        sum(not ok for ok, _ in results.values()),
    )
    return results
