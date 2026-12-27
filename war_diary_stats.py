"""Cached raw-kill totals from completed public match exports."""
from collections import Counter, defaultdict
from datetime import datetime
import ipaddress
import json
import re
from urllib.parse import parse_qs, urlparse

from aiohttp.resolver import DefaultResolver

SCORES = ("combat", "offense", "defense", "support")
TOTAL_FIELDS = (*SCORES, "vehicles_destroyed")
GRENADE_WEAPONS = {"MK2 GRENADE", "MK 2 GRENADE", "MK II GRENADE", "M24 STIELHANDGRANATE",
                   "M24 GRENADE", "MILLS BOMB", "NO.82 GRENADE", "NO. 82 GRENADE", "RG-42 GRENADE",
                   "RGD-33 GRENADE", "F1 GRENADE", "FRAG GRENADE", "GRENADE"}
SATCHEL_WEAPONS = {"SATCHEL", "SATCHEL CHARGE"}
WEAPON_AWARDS = {"grenade_kills": GRENADE_WEAPONS, "satchel_kills": SATCHEL_WEAPONS}


# Verified against the December 2026 7DR export by UUID, end time, roster size
# and all four score totals. Never infer CRCON IDs from dates or map names.
MIGRATED_GAMES = {
    "4460b888-bcc1-544b-97f5-fe7c7dfd224b": 2812,
    "db5ba3b8-f632-53dd-89df-5269113d97ed": 2832,
    "ffcb60c2-7022-5a55-8f7c-e8fb8fe5402d": 2880,
    "57fb77df-4013-5a21-a8f4-bcf3e12552c1": 2896,
    "bef5a5c2-5e00-5aee-89c7-d598d1bbdd96": 2906,
    "c6051c6b-c3c7-5f1a-b736-73bc968d0f77": 2926,
    "3295c4ed-99a1-5e2b-b80c-6ee87eb4bdd0": 2951,
    "8d393d13-3457-5b8f-af84-02e88d0c2e5b": 2999,
    "2b54970e-e27e-5421-9e92-31e3b7e9edbd": 3005,
    "b8cad1aa-7a27-588d-a743-5f02bcfe11a0": 3016,
    "f2b535b7-0e81-58e0-937a-f33ce1693ea2": 3075,
    "3efbd263-0994-5e4d-be37-364f86c2360d": 3111,
    "fb71e7f8-0486-5465-bdb0-1f693ef1921d": 3117,
    "5cb1a8fd-ea77-5756-9a03-a3371ba285c3": 3132,
    "653eee45-195f-5a39-a053-1feca6e7d907": 3140,
}
CRCON_API = "https://7drstats.hllfrontline.com/api/get_map_scoreboard?map_id="
MIGRATED_SOURCES = {CRCON_API + str(game): mid for mid, game in MIGRATED_GAMES.items()}


def source_url(link):
    from cogs.wardiary import WarDiaryCog, _canonical_stats_link
    canonical = _canonical_stats_link(str(link or ""))
    if not canonical:
        raise ValueError("Missing stats link")
    parsed = urlparse(canonical)
    if parsed.username or parsed.password or parsed.scheme not in {"http", "https"}:
        raise ValueError("Unsupported stats link")
    host = (parsed.hostname or "").lower()
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None and not address.is_global:
        raise ValueError("Stats host must be public")
    mid = archived_match_id(canonical)
    if mid:
        if parsed.port not in (None, 443) or parsed.params:
            raise ValueError("Unsupported Bifrost match URL")
        if mid in MIGRATED_GAMES:
            return CRCON_API + str(MIGRATED_GAMES[mid])
        slug = parsed.path.split("/")[2]
        return f"https://bifroststats.com/hll/{slug}/{mid}/crcon"
    api = WarDiaryCog._crcon_match_api_url(canonical)
    if not api:
        raise ValueError("Use a specific completed match stats link")
    if host == "7drstats.hllfrontline.com" and urlparse(api).path == "/api/get_map_scoreboard":
        return CRCON_API + str(int(parse_qs(urlparse(api).query)["map_id"][0]))
    return api


class PublicResolver(DefaultResolver):
    async def resolve(self, host, port=0, family=0):
        records = await super().resolve(host, port, family)
        if not records or any(not ipaddress.ip_address(record["host"]).is_global for record in records):
            raise ValueError("Stats host must resolve to public addresses")
        return records


def weapon_counts(raw):
    if not isinstance(raw, dict):
        return None
    counts = Counter()
    for label, count in raw.items():
        if not isinstance(label, str) or type(count) is not int or count <= 0:
            continue
        name = " ".join(label.split()).upper()
        if name not in {"", "UNKNOWN", "UNKNOWN WEAPON", "NONE", "N/A", "NULL"}:
            counts[name] += count
    return dict(counts)


def parse_export(payload, source):
    if not isinstance(payload, dict) or payload.get("failed") or payload.get("rosterComplete") is False:
        raise ValueError("Invalid or incomplete stats export")
    result = payload.get("result")
    if not isinstance(result, dict):
        raise ValueError("Invalid match result")
    parsed = urlparse(source)
    expected = parse_qs(parsed.query).get("map_id", [parsed.path.split("/")[-2]])[0]
    if str(result.get("id")).lower() != expected.lower() or not result.get("end"):
        raise ValueError("Wrong match or match has not ended")
    players = result.get("player_stats")
    if not isinstance(players, list) or not players:
        raise ValueError("No player stats available")
    rows, seen = [], set()
    for player in players:
        if not isinstance(player, dict):
            raise ValueError("Invalid player record")
        identity = str(player.get("player_id") or "").strip()
        if not identity or identity in seen:
            raise ValueError("Missing or duplicate player ID")
        seen.add(identity)
        values = [player.get(key) for key in ("kills", "deaths", "time_seconds")]
        if any(not isinstance(value, int) or isinstance(value, bool) or value < 0 for value in values):
            raise ValueError("Invalid player totals")
        scores = {key: player[key] if type(player.get(key)) is int else None for key in SCORES}
        # vehicle_kills counts kills from a vehicle, not vehicles destroyed.
        vehicles = player.get("vehicles_destroyed")
        scores["vehicles_destroyed"] = vehicles if type(vehicles) is int and vehicles >= 0 else None
        rows.append(dict(player_id=identity, name=str(player.get("player") or "Unknown player"),
                         kills=values[0], deaths=values[1], seconds=values[2],
                         weapons=weapon_counts(player.get("weapons")), **scores))
    return rows


async def fetch_export(session, source):
    async with session.get(source, allow_redirects=False) as response:
        if response.status != 200:
            raise ValueError(f"Stats server returned HTTP {response.status}")
        body = bytearray()
        async for chunk in response.content.iter_chunked(65536):
            body.extend(chunk)
            if len(body) > 8 * 1024 * 1024:
                raise ValueError("Stats export is too large")
        return parse_export(json.loads(body), source)


def archived_match_id(link):
    """Identify the same Bifrost match across hosts, map slugs and export links."""
    from config.hll_API_config import bifrost_stats_host
    parsed = urlparse(str(link or "").strip())
    if not bifrost_stats_host(parsed.hostname or ""):
        return None
    match = re.fullmatch(r"/hll/[\w-]+/([\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12})(?:/crcon)?/?",
                         parsed.path, re.I | re.ASCII)
    return match[1].lower() if match else None


def sources(records, *, cached_imports=None):
    # Prefer an existing archive even if the original host has since disappeared.
    archived = {}
    for url, saved in (cached_imports or {}).items():
        if saved.get("updated_at") and saved.get("rows"):
            mid = archived_match_id(url) or MIGRATED_SOURCES.get(url)
            if mid and (mid not in archived or saved["updated_at"] > cached_imports[archived[mid]]["updated_at"]):
                archived[mid] = url
    linked = {}
    for record in records:
        try:
            link = record.get("stats_link")
            target = source_url(link)
            mid = archived_match_id(link) or MIGRATED_SOURCES.get(target)
            source = archived.get(mid, target)
            if mid:
                archived.setdefault(mid, source)
        except (ValueError, TypeError):
            continue
        linked.setdefault(source, []).append(record)
    return linked


def enrich_archive(previous, rows):
    """Fill missing stats by player ID without changing archived match totals."""
    by_id = {row["player_id"].casefold(): row for row in rows}
    enriched = []
    for old in previous:
        new = by_id.get(old["player_id"].casefold(), {})
        row = old.copy()
        for key in (*TOTAL_FIELDS, "weapons"):
            if row.get(key) is None and new.get(key) is not None:
                row[key] = new[key]
        enriched.append(row)
    if enriched == previous:
        raise ValueError("No missing stats recovered for archived players")
    return enriched


def clan_tag(name):
    return bool(re.search(r"(?i)(?<![a-z0-9])7dr(?![a-z0-9])", name) or re.sub(r"[^a-z0-9]", "", name.lower()).startswith("7dr"))


def match_date(record):
    date = str(record.get("match_date") or "").strip()
    for fmt in ("%d/%m/%y", "%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(date, fmt).date()
        except ValueError:
            continue
    return None


def top_weapons(weapons, totals):
    result = []
    ranked = sorted(weapons.items(), key=lambda item: (-item[1].total(), item[0]))
    for name, players in ranked[:5]:
        leaders = sorted(players, key=lambda pid: (-players[pid], totals[pid]["name"].casefold(), pid))
        result.append(dict(name=name, kills=players.total(), leaders=[
            dict(name=totals[pid]["name"], kills=players[pid]) for pid in leaders[:5]
        ]))
    return result


def leaderboard(records, imports, known_ids=(), *, clan_only=True, year=None, month=None):
    if month is not None and year is None:
        raise ValueError("A calendar month needs a year")
    if year is not None:
        records = [record for record in records if (played := match_date(record)) is not None
                   and played.year == year and (month is None or played.month == month)]
    linked = sources(records, cached_imports=imports)
    valid = [source for source, entries in linked.items() if len(entries) == 1 and imports.get(source, {}).get("updated_at")]
    ids = set(known_ids)
    for source in valid:
        ids.update(row["player_id"] for row in imports[source]["rows"] if clan_tag(row["name"]))
    totals = {}
    weapons = defaultdict(Counter)
    for source in sorted(valid, key=lambda item: imports[item]["updated_at"]):
        for row in imports[source]["rows"]:
            if clan_only and row["player_id"] not in ids:
                continue
            total = totals.setdefault(row["player_id"], dict(player_id=row["player_id"], name=row["name"], kills=0, deaths=0, matches=0, seconds=0,
                                                            score_matches=dict.fromkeys(SCORES, 0)))
            total["name"] = row["name"]
            if month is not None:
                total["best_kills"] = max(total.get("best_kills", 0), row["kills"])
            counts = row.get("weapons") or {}
            for weapon, count in counts.items():
                weapons[weapon][row["player_id"]] += count
            coverage = total["score_matches"]
            if month is not None and (counts or row["kills"] == 0):
                for key, labels in WEAPON_AWARDS.items():
                    total[key] = total.get(key, 0) + sum(counts.get(label, 0) for label in labels)
                    if sum(counts.values()) >= row["kills"]:
                        coverage[key] = coverage.get(key, 0) + 1
            for key in ("kills", "deaths", "seconds"):
                total[key] += row[key]
            for key in TOTAL_FIELDS:
                if row.get(key) is not None:
                    total[key] = total.get(key, 0) + row[key]
                    coverage[key] = coverage.get(key, 0) + 1
            total["matches"] += 1
    rows = sorted(totals.values(), key=lambda row: (-row["kills"], row["name"].casefold(), row["player_id"]))
    last_kills, rank = None, 0
    for index, row in enumerate(rows, 1):
        if row["kills"] != last_kills:
            rank = index
        last_kills = row["kills"]
        row.update(rank=rank, kd=round(row["kills"] / row["deaths"], 2) if row["deaths"] else None,
                   kills_per_minute=round(row["kills"] * 60 / row["seconds"], 2) if row["seconds"] else None)
        for key in TOTAL_FIELDS:
            row.setdefault(key, None)
    return dict(rows=rows, recorded=len(records), imported=len(valid),
                top_weapons=top_weapons(weapons, totals),
                weapon_kills=sum(counts.total() for counts in weapons.values()),
                missing_links=sum(not record.get("stats_link") for record in records),
                unsupported_links=sum(bool(record.get("stats_link")) for record in records) - sum(len(entries) for entries in linked.values()),
                duplicate_links=sum(len(entries) for entries in linked.values() if len(entries) > 1),
                failed=sum(bool(imports.get(source, {}).get("error")) for source in linked if source not in valid),
                pending=sum(len(entries) == 1 and source not in imports for source, entries in linked.items()),
                stale=sum(bool(imports[source].get("error")) for source in valid),
                updated_at=max((imports[source]["updated_at"] for source in valid), default=None))
