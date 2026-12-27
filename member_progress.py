"""Read-only member dashboard. A selected Discord identity is not authentication."""
from contextlib import closing
from pathlib import Path
import sqlite3

import hll_ratings
from war_diary_stats import SCORES, match_date, sources


def match_history(records, imports, player_id):
    games = []
    for url, matches in sources(records, cached_imports=imports).items():
        archive = imports.get(url, {})
        if len(matches) != 1 or not archive.get("updated_at"):
            continue
        match = matches[0]
        row = next((r for r in archive["rows"] if r["player_id"].strip().casefold() == player_id), None)
        if not row:
            continue
        day = match_date(match)
        games.append({
            "day": day.isoformat() if day else None,
            "map": match.get("map_name") or "Unknown map",
            "opponent": match.get("opponent_clan_name") or "Unknown opponent",
            "stale": bool(archive.get("error")),
            **{key: row.get(key) for key in ("kills", "deaths", "seconds", *SCORES, "weapons")},
        })
    return sorted(games, key=lambda g: g["day"] or "")


def high_scores(user_id, eligible):
    from cogs import HLLInfLeaderboard as inf, HLLArmLeaderboard as arm

    scores = []
    for group, path, query, stats in (
        ("Infantry & Recon", inf.DB_FILE,
         "SELECT stat, MAX(value) FROM submissions WHERE proof_verified = 1 AND user_id = ? GROUP BY stat",
         inf.STATS if eligible else []),
        ("Armour crew", arm.DB_FILE,
         "SELECT stat, MAX(value) FROM submissions_arm WHERE proof_verified = 1 "
         "AND instr(',' || crew_key || ',', ',' || ? || ',') > 0 GROUP BY stat", arm.STATS_ARM),
    ):
        if not stats or not Path(path).is_file():
            continue
        with closing(sqlite3.connect(path)) as db:
            best = dict(db.execute(query, (str(user_id),)))
        for stat in stats:
            if stat in best:
                value = best[stat]
                if group == "Armour crew" and arm.is_life_stat(stat):
                    value = arm.format_seconds_as_hhmmss(value)
                scores.append(dict(group=group, stat=stat, value=str(value)))
    return scores


def profile(user_id, eligible, records, imports):
    result = dict(linked=False, games=[], ratings=[], scores=[], warnings=[])
    try:
        result["scores"] = high_scores(user_id, eligible)
    except sqlite3.Error:
        result["warnings"].append("Verified high scores are temporarily unavailable.")
    try:
        player = next(iter(hll_ratings.roster(user_id)), None)
    except (OSError, KeyError, ValueError):
        result["warnings"].append("The T17 index is temporarily unavailable.")
        return result
    if player:
        result["linked"] = True
        result["games"] = match_history(records, imports, player)
        try:
            result["ratings"] = hll_ratings.history(hll_ratings.player_key(player))
        except sqlite3.Error:
            result["warnings"].append("HLL Records history is temporarily unavailable.")
    return result
