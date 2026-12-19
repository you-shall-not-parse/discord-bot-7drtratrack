"""Build a private, self-contained rehearsal zipapp from the verified 7DR export."""
import csv
import hashlib
import io
import json
import sys
from collections import Counter
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from bifrost_preflight import build, require, rows

SOURCE = "520553d0836713ab3c97ec2790020293ba24eefae0664123a32246b60841697a"
HERE = Path(__file__).resolve().parent


def tally(entries, key):
    values = Counter()
    for entry in entries:
        values[entry[key]] += int(entry["count"])
    return json.dumps(values, ensure_ascii=False, separators=(",", ":"))


def prepare(z):
    matches, players = build(z)
    metadata = {m["match_id"]: m for m in rows(z, "matches") if m["game_type"] == "HLL"}
    details = {}
    for path in z.namelist():
        if path.startswith("match_reports/HLL/") and path.endswith(".json"):
            doc = json.loads(z.read(path))
            details[doc["match_id"]] = doc["breakdowns"]
    maps = []
    for record in matches:
        m = metadata[record[0]]
        maps.append((*record, int(m["allied_score"]), int(m["axis_score"]),
                     int(m["duration_seconds"])))
    stats = []
    for p in rows(z, "player_matches"):
        if p["game_type"] != "HLL":
            continue
        mid, pid = p["match_id"], p["player_id"]
        b = details[mid][pid]
        require(b["matchId"] == mid and b["playerId"] == pid and
                metadata[mid]["map_id"] == p["map_id"], "Breakdown mismatch")
        k, d, t = (int(p[key]) for key in ("kills", "deaths", "time_played_seconds"))
        stats.append((mid, pid, p["player_name"], k, d, int(p["teamkills"]), t,
                      round(k / max(1, t / 60), 2), round(d / max(1, t / 60), 2),
                      round(k / max(1, d), 2),
                      *(int(p[key]) for key in ("combat_score", "offensive_score",
                        "defensive_score", "support_score", "player_level",
                        "vehicle_kills", "vehicles_destroyed")),
                      *(int(b[key]) for key in ("killStreak", "deathStreak",
                        "teamkillsReceived", "longestLifeSecs", "shortestLifeSecs")),
                      tally(b["killsByWeapon"], "weapon"), tally(b["deathsByWeapon"], "weapon"),
                      tally(b["mostKilled"], "playerId"), tally(b["killedMostBy"], "playerId")))
    require([(s[0], s[1]) for s in stats] == players, "Player selection mismatch")
    require(len(set(s[1] for s in stats)) == 5215, "Unexpected identity count")
    return maps, stats


def bundle(source):
    require(hashlib.sha256(source.read_bytes()).hexdigest() == SOURCE, "Wrong archive")
    with ZipFile(source) as z:
        maps, stats = prepare(z)
    sql = (HERE / "bifrost_rehearse.sql").read_text(encoding="utf8")
    for table, data in (("bf_maps", maps), ("bf_stats", stats)):
        buf = io.StringIO()
        csv.writer(buf, quoting=csv.QUOTE_ALL, lineterminator="\n").writerows(data)
        sql = sql.replace("-- COPY " + table, f"COPY {table} FROM STDIN WITH (FORMAT csv);\n"
                          + buf.getvalue() + "\\.")
    target = source.with_suffix(".v2.rehearsal.pyz")
    with ZipFile(target, "x", compression=ZIP_DEFLATED) as out:
        out.write(HERE / "bifrost_rehearse.py", "__main__.py")
        out.writestr("rehearse.sql", sql)
    print(target, len(maps), len(stats), hashlib.sha256(target.read_bytes()).hexdigest())


if __name__ == "__main__":
    bundle(Path(sys.argv[1]))
