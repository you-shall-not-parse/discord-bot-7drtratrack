"""Match-local kill-feed challenges; no network or Discord dependencies."""
from collections import deque
from typing import Any


CHALLENGE_NAMES = {
    "first_blood": "First blood", "kills": "Kill target", "kill_streak": "Kill streak",
    "quick_double": "Quick double",
    "sidearm": "Sidearm showdown", "melee": "Melee champion",
}
DEFAULT_CHALLENGES = {
    "first_blood": {"target": 1, "months": 3},
    "kill_streak": {"target": 7, "months": 3},
    "quick_double": {"target": 2, "months": 3},
    "sidearm": {"target": 3, "months": 3},
    "melee": {"target": 1, "months": 3},
}


def weapon_key(value: str) -> str:
    return "".join(char for char in value.upper() if char.isalnum())


SIDEARMS = {weapon_key(name) for name in (
    "M1911", "COLT M1911", "LUGER P08", "P08", "WALTHER P38", "P38", "P1",
    "TOKAREV TT33", "TT33", "NAGANT M1895", "M1895", "WEBLEY MK VI", "WEBLEY MKVI",
    "WELROD", "BROWNING HI POWER", "BROWNING HP", "M1917 REVOLVER",
)}


def active_challenges(award: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    if not award:
        return {}
    if "challenges" in award:
        return {name: settings for name, settings in award["challenges"].items() if name in CHALLENGE_NAMES}
    return {"kills": {"target": award["kills"], "months": 3}}


def load_award(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    if "challenges" not in value:
        kills = value.get("kills")
        return {"kills": kills} if type(kills) is int and 1 <= kills <= 10000 else None
    raw = value["challenges"]
    if not isinstance(raw, dict):
        return None
    valid = {}
    for name, settings in raw.items():
        if name not in CHALLENGE_NAMES or not isinstance(settings, dict):
            continue
        target, months = settings.get("target"), settings.get("months", 3)
        if type(target) is not int or not 1 <= target <= 10000 or type(months) is not int or not 1 <= months <= 12:
            continue
        if name in {"first_blood", "melee"}:
            target = 1
        if name == "quick_double":
            target = 2
        if name == "kill_streak" and target == 5:
            target = 7  # Migrate the previous default while retaining custom targets.
        valid[name] = {"target": target, "months": months}
    return {"challenges": valid} if valid else None


def challenge_rule(name: str, settings: dict[str, Any]) -> str:
    target = settings["target"]
    return {
        "first_blood": "First blood - First Enemy kill",
        "kills": f"Kill Target - First to {target} enemy kills",
        "kill_streak": f"Kill streak - {target} enemy kills without dying",
        "quick_double": "Quick double - 2 enemy kills within 5 seconds",
        "sidearm": f"Sidearm showdown - {target} pistol kills",
        "melee": "Melee champion - First enemy melee kill",
    }[name]


def rules_messages(award: dict[str, Any] | None) -> list[str]:
    """Each moderator message must fit the 200-character message budget."""
    challenges = active_challenges(award)
    if not challenges:
        return []
    suffix = "\ndiscord.gg/7DR"
    messages = []
    current = ""
    current_months = None
    for name, settings in challenges.items():
        prefix = f"Reward is {settings['months']} months VIP, enemy kills only, first to reach!\n"
        if current and current_months != settings["months"]:
            messages.append(current + suffix)
            current = ""
        if not current:
            current = prefix
        current_months = settings["months"]
        rule = challenge_rule(name, settings)
        separator = "" if current == prefix else "\n"
        if len(current + separator + rule + suffix) > 200:
            messages.append(current + suffix)
            current = prefix
            separator = ""
        current += separator + rule
    messages.append(current + suffix)
    return messages


class ChallengeTracker:
    def __init__(self) -> None:
        self.kills: dict[str, int] = {}
        self.streaks: dict[str, int] = {}
        self.recent: dict[str, deque[float]] = {}
        self.sidearms: dict[str, int] = {}
        self.winners: dict[str, str] = {}
        self.rewarded: set[str] = set()
        self.first_kill_seen = False

    def death(self, identity: str) -> None:
        if identity:
            self.streaks[identity] = 0

    def kill(self, identity: str, weapon: str, timestamp: float,
             challenges: dict[str, dict[str, Any]]) -> tuple[str, dict[str, Any]] | None:
        first = not self.first_kill_seen
        self.first_kill_seen = True
        self.kills[identity] = self.kills.get(identity, 0) + 1
        self.streaks[identity] = self.streaks.get(identity, 0) + 1
        recent = self.recent.setdefault(identity, deque(maxlen=2))
        recent.append(timestamp)
        key = weapon_key(weapon)
        if key in SIDEARMS:
            self.sidearms[identity] = self.sidearms.get(identity, 0) + 1
        if identity in self.rewarded:
            return None
        # Fixed priority makes simultaneous completions deterministic.
        for name in CHALLENGE_NAMES:
            settings = challenges.get(name)
            if not settings or name in self.winners:
                continue
            target = settings["target"]
            completed = {
                "first_blood": first,
                "kills": self.kills[identity] >= target,
                "kill_streak": self.streaks[identity] >= target,
                "quick_double": len(recent) == 2 and 0 <= recent[-1] - recent[0] <= 5,
                "sidearm": key in SIDEARMS and self.sidearms.get(identity, 0) >= target,
                "melee": any(word in key for word in ("SHOVEL", "KNIFE", "SPADE", "FELDSPATEN", "MACHETE")),
            }[name]
            if completed:
                self.winners[name] = identity
                self.rewarded.add(identity)
                return name, settings
        return None
