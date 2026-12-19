"""Read-only VIP audit and optional War Diary UUID comparison on OCI."""
import argparse
import asyncio
from collections import Counter
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

from dotenv import load_dotenv


def audit_vips(members, vips, grants):
    from hll_API_backend import HLLBackendError, vip_expiry

    ids = [str(m.get("t17_id") or "").strip().casefold() for m in members]
    counts = Counter(ids)
    totals = Counter()
    for member, key in zip(members, ids):
        if not key:
            status = "Unresolved T17"
        elif counts[key] > 1:
            status = "Duplicate T17"
        elif key not in vips:
            status = "Missing VIP"
        else:
            try:
                expiry = vip_expiry(vips[key])
            except HLLBackendError:
                status = "Unknown expiry"
            else:
                if expiry is None:
                    status = ("Permanent and managed" if grants.get(key, {}).get("member_id") == member["user_id"]
                              else "Permanent but untracked")
                else:
                    status = "Timed" if expiry > datetime.now(timezone.utc) else "Expired"
        totals[status] += 1
        if status != "Permanent and managed":
            print(status, member.get("display_name", "(unnamed)"))
    print(f"Basic Trained indexed: {len(ids)} | CRCON VIPs: {len(vips)}")
    for status, count in sorted(totals.items()):
        print(f"{status}: {count}")
    if not ids or totals["Permanent and managed"] != len(ids):
        print("Coverage is incomplete. Review the exceptions and latest t17_vip_sync log.")


def audit_matches(records, imports, mapping):
    from war_diary_stats import archived_match_id, leaderboard

    archived = [r for r in records if archived_match_id(r.get("stats_link"))]
    matched = 0
    for row in archived:
        game = mapping.get(archived_match_id(row["stats_link"]))
        matched += game is not None
        print(row.get("match_date"), row.get("opponent_clan_name"), row.get("map_name"),
              f"https://7drstats.hllfrontline.com/games/{game}" if game else "No UUID match")
    print(f"Exact CRCON matches: {matched}/{len(archived)} historical UUID links")
    print("Historical matches counted from cache:", leaderboard(archived, imports)["imported"])
    print("All War Diary matches counted:", leaderboard(records, imports)["imported"], "of", len(records))


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--matches", action="store_true", help="Read mid,map_id CSV from stdin")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    load_dotenv(root / ".env")
    from config import MAIN_GUILD_ID
    from data_paths import data_dir
    from hll_API_backend import get_hll_backend_client

    def read(name):
        return json.loads((data_dir() / name).read_text(encoding="utf-8"))

    if args.matches:
        mapping = {mid.lower(): int(game) for mid, game in csv.reader(sys.stdin)}
        if not mapping:
            sys.exit("No match IDs received. Check the database query.")
        audit_matches(read("wardiary_state.json")["match_threads"], read("wardiary_stats_state.json"), mapping)
        return
    index = read("clan_t17_map.json")
    print("Saved T17 index updated:", index.get("updated_at"))
    members = [m for m in index["resolved_members"].values()
               if m.get("role_name") == "Basic Trained" and m.get("guild_id") == MAIN_GUILD_ID]
    try:
        grants = read("t17_role_vips_state.json")
    except FileNotFoundError:
        grants = {}
    audit_vips(members, await get_hll_backend_client("server_2").get_vips(), grants)


if __name__ == "__main__":
    asyncio.run(main())
