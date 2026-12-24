"""Appended to CRCON 12.4.0's scoreboard view at installation."""
import re
from collections import Counter, defaultdict


_PREFIX = re.compile(
    r"^(?:\[([A-Za-z0-9]{2,8})\]|\(([A-Za-z0-9]{2,8})\)|"
    r"<([A-Za-z0-9]{2,8})>|([A-Za-z0-9]{2,8})\s*[|/_-]|([A-Z0-9]{2,8})\s)"
)
_RANKS = {"PTE", "LCPL", "CPL", "SGT", "SSGT", "LT", "2LT", "CAPT", "MAJ", "COL"}


def clan_tag(name, soldier_tag):
    # Prefer match-time evidence to a player's potentially newer affiliation.
    match = _PREFIX.match((name or "").strip())
    if match:
        tag = next(value for value in match.groups() if value).upper()
        if (match.lastindex <= 3 or tag not in _RANKS) and not tag.isdigit():
            return tag
    tag = (soldier_tag or "").strip().strip("[]()<>").strip().upper()
    if 1 <= len(tag) <= 12 and any(c.isalpha() for c in tag):
        return tag
    return None


def count_clans(players):
    counts = defaultdict(lambda: {"allies": Counter(), "axis": Counter()})
    for game, side, tag in players:
        if tag and side in ("allies", "axis"):
            counts[game][side][tag] += 1
    return {
        game: {
            side: [
                {"tag": tag, "count": n}
                for tag, n in sorted(tags.items(), key=lambda pair: (-pair[1], pair[0]))
                if n > 15
            ]
            for side, tags in teams.items()
        }
        for game, teams in counts.items()
    }


def page_clans(sess, games):
    from sqlalchemy.orm import load_only
    from rcon.maps import Team
    from rcon.models import PlayerStats, PlayerSoldier

    if not games:
        return {}
    # Both keys are unique (player per match, soldier per player). The Maps
    # instances stay in the session identity map for detect_team(). No per-row API calls.
    rows = (
        sess.query(PlayerStats, PlayerSoldier.clan_tag)
        .outerjoin(PlayerSoldier, PlayerSoldier.player_id_id == PlayerStats.player_id_id)
        .filter(PlayerStats.map_id.in_([game.id for game in games]))
        .options(load_only(PlayerStats.map_id, PlayerStats.name, PlayerStats.units,
                           PlayerStats.weapons, PlayerStats.death_by_weapons))
        .yield_per(500)
    )
    sides = {Team.ALLIES: "allies", Team.AXIS: "axis"}

    def tagged():
        for stat, soldier_tag in rows:
            tag = clan_tag(stat.name, soldier_tag)
            if not tag:
                continue
            try:
                side = sides.get(stat.detect_team()["side"])
            except (TypeError, KeyError, AttributeError, ValueError):
                # Some imported scoreboards contain incomplete weapon or unit data.
                continue
            yield stat.map_id, side, tag

    return count_clans(tagged())
