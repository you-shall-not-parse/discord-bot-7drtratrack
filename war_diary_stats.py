"""Cached raw-kill totals from completed public match exports."""
import ipaddress
import json
import re
from urllib.parse import parse_qs, urlparse

from aiohttp.resolver import DefaultResolver

SCORES = ("combat", "offense", "defense", "support")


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
        slug = parsed.path.split("/")[2]
        return f"https://{host.rstrip('.')}/hll/{slug}/{mid}/crcon"
    api = WarDiaryCog._crcon_match_api_url(canonical)
    if not api:
        raise ValueError("Use a specific completed match stats link")
    return api


class PublicResolver(DefaultResolver):
    async def resolve(self, host, port=0, family=0):
        records = await super().resolve(host, port, family)
        if not records or any(not ipaddress.ip_address(record["host"]).is_global for record in records):
            raise ValueError("Stats host must resolve to public addresses")
        return records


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
        rows.append(dict(player_id=identity, name=str(player.get("player") or "Unknown player"),
                         kills=values[0], deaths=values[1], seconds=values[2], **scores))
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
            mid = archived_match_id(url)
            if mid and (mid not in archived or saved["updated_at"] > cached_imports[archived[mid]]["updated_at"]):
                archived[mid] = url
    linked = {}
    for record in records:
        try:
            link = record.get("stats_link")
            mid = archived_match_id(link)
            source = archived.get(mid) or source_url(link)
            if mid:
                archived.setdefault(mid, source)
        except (ValueError, TypeError):
            continue
        linked.setdefault(source, []).append(record)
    return linked


def clan_tag(name):
    return bool(re.search(r"(?i)(?<![a-z0-9])7dr(?![a-z0-9])", name) or re.sub(r"[^a-z0-9]", "", name.lower()).startswith("7dr"))


def leaderboard(records, imports, known_ids=(), *, clan_only=True):
    linked = sources(records, cached_imports=imports)
    valid = [source for source, entries in linked.items() if len(entries) == 1 and imports.get(source, {}).get("updated_at")]
    ids = set(known_ids)
    for source in valid:
        ids.update(row["player_id"] for row in imports[source]["rows"] if clan_tag(row["name"]))
    totals = {}
    for source in sorted(valid, key=lambda item: imports[item]["updated_at"]):
        for row in imports[source]["rows"]:
            if clan_only and row["player_id"] not in ids:
                continue
            total = totals.setdefault(row["player_id"], dict(player_id=row["player_id"], name=row["name"], kills=0, deaths=0, matches=0, seconds=0,
                                                            score_matches=dict.fromkeys(SCORES, 0)))
            total["name"] = row["name"]
            for key in ("kills", "deaths", "seconds"):
                total[key] += row[key]
            for key in SCORES:
                if row.get(key) is not None:
                    total[key] = total.get(key, 0) + row[key]
                    total["score_matches"][key] += 1
            total["matches"] += 1
    rows = sorted(totals.values(), key=lambda row: (-row["kills"], row["name"].casefold(), row["player_id"]))
    last_kills, rank = None, 0
    for index, row in enumerate(rows, 1):
        if row["kills"] != last_kills:
            rank = index
        last_kills = row["kills"]
        row.update(rank=rank, kd=round(row["kills"] / row["deaths"], 2) if row["deaths"] else None,
                   kills_per_minute=round(row["kills"] * 60 / row["seconds"], 2) if row["seconds"] else None)
        for key in SCORES:
            row.setdefault(key, None)
    return dict(rows=rows, recorded=len(records), imported=len(valid),
                missing_links=sum(not record.get("stats_link") for record in records),
                unsupported_links=sum(bool(record.get("stats_link")) for record in records) - sum(len(entries) for entries in linked.values()),
                duplicate_links=sum(len(entries) for entries in linked.values() if len(entries) > 1),
                failed=sum(bool(imports.get(source, {}).get("error")) for source in linked if source not in valid),
                pending=sum(len(entries) == 1 and source not in imports for source, entries in linked.items()),
                stale=sum(bool(imports[source].get("error")) for source in valid),
                updated_at=max((imports[source]["updated_at"] for source in valid), default=None))
