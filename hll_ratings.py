"""7DR's HLL Records snapshots. All reporting dates are UK calendar dates."""
from __future__ import annotations

import asyncio
from calendar import monthrange
import hashlib
import json
import math
import sqlite3
from contextlib import closing
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import aiohttp

from config import MAIN_GUILD_ID
from data_paths import data_path

BALANCE_URL = "https://hllrecords.com/api/balance"
BALANCE_HEADERS = {
    "User-Agent": "7DR-HLLFrontline/1.0 (+https://hllfrontline.com)",
    "Accept": "application/json",
    # HLL Records' public API instructions for automated clients.
    "X-HLLRecords-Bot-Detection": "bypass",
}
DB_PATH = data_path("hll_ratings.db")
UK = ZoneInfo("Europe/London")
CAPTURE_TIME = time(23, 50, tzinfo=UK)
METRICS = ("hscore", "elo", "rank")
RAT_TIERS = {
    "average": (1, "Support Rat"),
    "capable": (2, "Scrapper Rat"),
    "skilled": (3, "Hunter Rat"),
    "highlyskilled": (4, "Cutthroat Rat"),
}


def roster(user_id: int | None = None) -> dict[str, str]:
    from clan_t17_lookup import CLAN_T17_MAP_FILE
    from cogs.t17_role_vips import ROLE_NAME

    with open(CLAN_T17_MAP_FILE, encoding="utf-8") as handle:
        members = json.load(handle)["resolved_members"]
    result = {}
    for member in members.values():
        if not isinstance(member, dict) or member.get("guild_id") != MAIN_GUILD_ID or member.get("role_name") != ROLE_NAME:
            continue
        if user_id is not None and member.get("user_id") != user_id:
            continue
        player = str(member.get("t17_id") or "").strip().casefold()
        if player:
            name = member.get("display_name") or member.get("username") or ""
            result[player] = str(name).split("#", 1)[0].strip()
    return result


def _number(value):
    return value if type(value) in (int, float) and math.isfinite(value) else None


def player_key(player: str) -> str:
    return hashlib.sha256(player.encode()).hexdigest()[:24]


def _parse_player(item, player, nickname):
    # Unrated players receive synthetic impact from the balance model.
    # They must not compete for an award or lower the clan's average.
    rated = item.get("hasSkillRating")
    if not isinstance(rated, bool):
        raise ValueError("Missing HLL Records rating status")
    hscore = _number(item.get("overallRating"))
    if hscore is None:
        hscore = _number(item.get("skillScore"))
    if rated and hscore is None:
        raise ValueError("Missing H-Score for a rated player")
    status = item.get("infantryKillEloStatus")
    rank = item.get("infantryKillEloRank")
    ranked = status == "ranked" and type(rank) is int and rank > 0
    return {
        "player": player_key(player),
        "name": nickname or str(item.get("name") or "Unknown player")[:100],
        "hscore": hscore if rated else None,
        "tier": str(item.get("skillTier") or "")[:60] if rated else "",
        "impact": _number(item.get("winImpact")) if rated else None,
        "elo": _number(item.get("infantryKillElo")) if status else None,
        "rank": rank if ranked else None,
        "delta14": _number(item.get("infantryKillEloDelta14Days")) if ranked else None,
        "status": status if status in ("ranked", "calibrating", "inactive") else "unrated",
        "last_seen": item.get("lastSeen") if isinstance(item.get("lastSeen"), str) else None,
    }


async def fetch_ratings(session, members):
    """Send IDs only, using up to ten independent 100-player rosters per call."""
    ids = list(members)
    rows = []
    for start in range(0, len(ids), 1000):
        if start:
            await asyncio.sleep(1.1)
        groups = {
            f"group{i // 100}": {"allies": [], "axis": [], "unknown": ids[i:i + 100]}
            for i in range(start, min(start + 1000, len(ids)), 100)
        }
        async with session.post(
            BALANCE_URL, headers=BALANCE_HEADERS, json={"rosters": groups}, allow_redirects=False
        ) as response:
            if response.status != 200:
                raise ValueError(f"HLL Records returned HTTP {response.status}")
            payload = await response.json()
        for key, group in groups.items():
            pending = set(group["unknown"])
            for item in payload["rosters"][key]["unknown"]:
                player = str(item["externalId"]).strip().casefold()
                if player not in pending:
                    raise ValueError("Unexpected or duplicate HLL Records player")
                pending.remove(player)
                rows.append(_parse_player(item, player, members[player]))
            if pending:
                raise ValueError("Incomplete HLL Records roster")
    return rows


def _connect():
    db = sqlite3.connect(DB_PATH, timeout=5)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS snapshots (
        day TEXT NOT NULL, captured TEXT NOT NULL, player TEXT NOT NULL, name TEXT NOT NULL,
        hscore REAL, tier TEXT, impact REAL, elo REAL, rank INTEGER, delta14 REAL,
        status TEXT, last_seen TEXT, PRIMARY KEY(day, player))""")
    db.execute("CREATE INDEX IF NOT EXISTS player_history ON snapshots(player, day)")
    return db


def save_snapshot(captured: datetime, rows: list[dict]):
    if not rows:
        raise ValueError("No mapped 7DR players")
    local = captured.astimezone(UK)
    day = local.date().isoformat()
    with closing(_connect()) as db, db:
        # Replace the whole day atomically, including any roster departures.
        db.execute("DELETE FROM snapshots WHERE day = ?", (day,))
        db.executemany("""INSERT INTO snapshots VALUES
            (:day,:captured,:player,:name,:hscore,:tier,:impact,:elo,:rank,:delta14,:status,:last_seen)""",
            (dict(row, day=day, captured=local.isoformat(timespec="seconds")) for row in rows))


def _claim_refresh(day: date) -> bool:
    # Commit before the POST so a restart after a 403 cannot trigger another try.
    with closing(_connect()) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS refresh_attempts (day TEXT PRIMARY KEY)")
        claimed = db.execute("""INSERT OR IGNORE INTO refresh_attempts(day)
                                SELECT :day WHERE NOT EXISTS (SELECT 1 FROM snapshots WHERE day = :day)""",
                             {"day": day.isoformat()})
        return claimed.rowcount == 1


async def refresh(*, manual: bool = False) -> bool:
    """An admin can use the UK day's single attempt before the scheduled close."""
    now = datetime.now(UK)
    if not manual and now.timetz() < CAPTURE_TIME:
        return False
    members = await asyncio.to_thread(roster)
    if not members:
        raise ValueError("No mapped Basic Trained members")
    if not await asyncio.to_thread(_claim_refresh, now.date()):
        return False
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25)) as session:
        rows = await fetch_ratings(session, members)
    await asyncio.to_thread(save_snapshot, now, rows)
    return True


def activity_cutoff(day: date) -> date:
    year, month = divmod(day.year * 12 + day.month - 3, 12)
    return date(year, month + 1, min(day.day, monthrange(year, month + 1)[1]))


def _recent(last_seen: str | None, cutoff: date) -> bool:
    try:
        seen = datetime.fromisoformat(last_seen)
    except (TypeError, ValueError):
        return False
    return (seen.astimezone(UK) if seen.tzinfo else seen).date() >= cutoff


def standings(period: date | None = None, *, active_only: bool = False) -> dict:
    """Use only the last snapshot in the requested month, or the latest for the website."""
    with closing(_connect()) as db:
        if period is None:
            end = db.execute("SELECT MAX(day) FROM snapshots").fetchone()[0]
        else:
            start = period.replace(day=1)
            after = (start + timedelta(days=32)).replace(day=1)
            end = db.execute("SELECT MAX(day) FROM snapshots WHERE day >= ? AND day < ?",
                             (start.isoformat(), after.isoformat())).fetchone()[0]
        if not end:
            return {"day": None, "baseline": None, "rows": []}
        # A month starts at the preceding day's close. When missing, use each
        # player's first available measurement in the month, never a rolling delta.
        opening = date.fromisoformat(end).replace(day=1) - timedelta(days=1)
        baseline = None
        first = {}
        for sample in db.execute("""SELECT day,player,hscore,elo,rank FROM snapshots
                                    WHERE day >= ? AND day < ? ORDER BY day""", (opening.isoformat(), end)):
            baseline = baseline or sample["day"]
            player = first.setdefault(sample["player"], {})
            for field in METRICS:
                if sample[field] is not None:
                    player.setdefault(field, sample[field])
        rows = [dict(row) for row in db.execute("SELECT * FROM snapshots WHERE day = ? ORDER BY name COLLATE NOCASE, player", (end,))]
    captured = rows[0]["captured"]
    cutoff = activity_cutoff(datetime.now(UK).date() if active_only and period is None else date.fromisoformat(end))
    active = [row for row in rows if _recent(row["last_seen"], cutoff)]
    if active_only:
        rows = active
    places = {}
    for place, score in enumerate(sorted((r["hscore"] for r in active if r["hscore"] is not None), reverse=True), 1):
        places.setdefault(score, place)
    for row in rows:
        row["clan_rank"] = places.get(row["hscore"]) if _recent(row["last_seen"], cutoff) else None
        # Translate on read so historic snapshots also use the clan's tier names.
        tier = "".join(c for c in (row["tier"] or "").casefold() if c.isalnum())
        row["tier_order"], row["tier"] = RAT_TIERS.get(tier, (None, ""))
        for field in METRICS:
            old = first.get(row["player"], {}).get(field)
            change = None
            if old is not None and row[field] is not None:
                change = round((row[field] - old) * (-1 if field == "rank" else 1), 2)
            row[field + "_gain"] = change
    return {"day": end, "baseline": baseline, "captured": captured, "rows": rows, "active_since": cutoff.isoformat()}


def member_rating(user_id: int):
    external_id = next(iter(roster(user_id)), None)
    if external_id:
        key = player_key(external_id)
        return next((row for row in standings()["rows"] if row["player"] == key), None)
    return None


def history(player: str) -> list[dict]:
    with closing(_connect()) as db:
        # Evaluate historical positions against the roster active on each saved day.
        db.create_function("recent", 2, lambda seen, day: _recent(seen, activity_cutoff(date.fromisoformat(day))))
        if player == "clan":
            result = db.execute("""SELECT day, ROUND(AVG(hscore),2) hscore, ROUND(AVG(elo),2) elo,
                ROUND(AVG(rank)) rank, ROUND(AVG(impact),2) impact, COUNT(hscore) rated
                FROM snapshots WHERE recent(last_seen, day) GROUP BY day ORDER BY day""")
        else:
            # Match standings: equal H-Scores share a place, unrated players have none.
            result = db.execute("""
                SELECT day, hscore, elo, rank, impact,
                       CASE WHEN s.hscore IS NOT NULL AND recent(s.last_seen, s.day) THEN 1 + (
                           SELECT COUNT(*) FROM snapshots AS other
                           WHERE other.day = s.day AND other.hscore > s.hscore
                             AND recent(other.last_seen, other.day)
                       ) END AS clan_rank
                FROM snapshots AS s WHERE player = ? ORDER BY day
            """, (player,))
        return [dict(row) for row in result]
