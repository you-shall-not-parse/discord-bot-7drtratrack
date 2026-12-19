"""Generate a rollback-only CRCON comparison for the 7DR December HLL export."""
import csv
import gzip
import io
import json
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID
from zipfile import ZipFile


def rows(archive, name):
    with archive.open(name + ".csv") as raw:
        yield from csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig", newline=""))


def require(ok, message):
    if not ok:
        raise ValueError(message)


def build(archive):
    matches, players, keys = {}, [], set()
    for m in rows(archive, "matches"):
        if m["game_type"] != "HLL" or int(m["players"]) == 0:
            continue
        mid = str(UUID(m["match_id"]))
        end = datetime.fromisoformat(m["match_end_time"])
        start = end - timedelta(seconds=int(m["duration_seconds"]))
        require(mid not in matches and start < end, "Duplicate or invalid match")
        keys.add((start, end, m["map_id"]))
        matches[mid] = (mid, str(UUID(m["server_id"])), start, end, m["map_id"],
                        int(m["players"]), m["finish_reason"])
    require(len(matches) == len(keys) == 523, "Unexpected count or duplicate CRCON match key")
    reports = set()
    for path in archive.namelist():
        if not path.startswith("match_reports/HLL/") or not path.endswith(".json"):
            continue
        doc = json.loads(archive.read(path))
        mid = doc["match_id"]
        if mid not in matches:
            continue
        report = doc["report"]
        require(mid not in reports and doc["game_type"] == report["gameType"] == "HLL"
                and report["matchId"] == mid and report["serverId"] == matches[mid][1],
                "Report identity mismatch")
        reports.add(mid)
    require(reports == matches.keys(), "Missing reports")
    counts = Counter()
    for p in rows(archive, "player_matches"):
        if p["game_type"] != "HLL":
            continue
        mid, pid = p["match_id"], p["player_id"]
        require(mid in matches and matches[mid][1] == p["server_id"] and
                len(pid) == 32 and all(c in "0123456789abcdefABCDEF" for c in pid),
                "Unmatched player or unexpected identifier")
        players.append((mid, pid))
        counts[mid] += 1
    require(len(set(players)) == len(players) == 15367 and
            all(counts[k] == v[5] for k, v in matches.items()), "Player counts differ")
    return sorted(matches.values(), key=lambda x: x[2]), players


def main(source):
    with ZipFile(source) as archive:
        matches, players = build(archive)
    target = source.with_suffix(".preflight.sql.gz")
    with gzip.open(target, "xt", encoding="utf-8", newline="") as out:
        out.write("""BEGIN;
SET LOCAL TIME ZONE 'UTC';
SET LOCAL statement_timeout = '60s';
CREATE TEMP TABLE bf_match(mid uuid PRIMARY KEY, source_id uuid, started timestamptz,
    ended timestamptz, layer text, participants int, reason text) ON COMMIT DROP;
CREATE TEMP TABLE bf_player(mid uuid, pid text, PRIMARY KEY(mid,pid)) ON COMMIT DROP;
""")
        for table, data in (("bf_match", matches), ("bf_player", players)):
            out.write(f"COPY {table} FROM STDIN WITH (FORMAT csv);\n")
            csv.writer(out, lineterminator="\n", quoting=csv.QUOTE_ALL).writerows(data)
            out.write("\\.\n")
        out.write("""SELECT current_database(),version_num FROM public.alembic_version;
SELECT source_id, count(*) AS matches, sum(participants) AS stats,
       min(started),max(ended) FROM bf_match GROUP BY source_id;
SELECT count(*) AS existing_matches,max(id) AS highest_id,
       count(*) FILTER (WHERE start >= '2026-12-18') AS recent_matches
FROM public.map_history WHERE server_number=1;
SELECT count(*) AS exact_matches FROM bf_match b JOIN public.map_history m
 ON m.server_number=1 AND m.start=b.started AND m."end"=b.ended AND m.map_name=b.layer;
SELECT m.id,m.map_name,m.start,m."end",count(*) AS overlapping_imports
FROM public.map_history m JOIN bf_match b ON m.start < b.ended AND
 COALESCE(m."end",now()) > b.started WHERE m.server_number=1
GROUP BY m.id,m.map_name,m.start,m."end" ORDER BY m.start LIMIT 20;
SELECT count(*) AS unique_players,count(s.id) AS existing_ids,
       count(*) FILTER (WHERE s.id IS NULL) AS new_ids
FROM (SELECT DISTINCT pid FROM bf_player) b
LEFT JOIN public.steam_id_64 s ON s.steam_id_64=b.pid;
SELECT id,map_name,result,match_time,game, left(game_layout::text,120) AS layout
FROM public.map_history WHERE server_number=1 ORDER BY start DESC LIMIT 4;
SELECT conrelid::regclass AS referencing_table,pg_get_constraintdef(oid)
FROM pg_constraint WHERE confrelid='public.map_history'::regclass;
ROLLBACK;
""")
    print(target, len(matches), len(players))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
