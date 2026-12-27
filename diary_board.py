"""Calendar-month rankings and the 7DR Desert Rat poster."""
from __future__ import annotations

import io
import re
from datetime import date
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from config.common import PROJECT_ROOT
from data_paths import data_dir
from war_diary_stats import match_date

MONTHS = ("January", "February", "March", "April", "May", "June",
          "July", "August", "September", "October", "November", "December")

# Name start, name end, value centre and the five printed row centres.
PANELS = {
    "kills":            (104, 402, 475, (500, 523, 547, 571, 595)),
    "deaths":           (654, 952, 1025, (500, 523, 547, 571, 595)),
    "combat":           (104, 407, 477, (753, 776, 799, 821, 844)),
    "support":          (654, 954, 1026, (753, 776, 799, 821, 844)),
    "best_kills":       (104, 406, 478, (1005, 1028, 1052, 1076, 1100)),
    "kills_per_minute": (654, 959, 1028, (1005, 1028, 1052, 1076, 1100)),
}
VEHICLE_ROLES = {"vehicles_22nd": 1099031811692183564, "vehicles_1_5th": 1259814883248177196}
SPECIALIST_PANELS = {
    "vehicles_22nd": (108, 388, 471, (705, 732, 758, 784, 811)),
    "satchel_kills": (665, 943, 1026, (705, 732, 758, 784, 811)),
    "grenade_kills": (108, 388, 471, (991, 1017, 1044, 1071, 1099)),
    "vehicles_1_5th": (665, 943, 1026, (992, 1018, 1045, 1072, 1100)),
}
RATING_PANELS = {
    "hscore":    (104, 383, 465, (559, 580, 601, 622, 643)),
    "elo":       (650, 932, 1016, (559, 580, 601, 622, 643)),
    "rank":      (104, 383, 465, (789, 810, 831, 852, 873)),
    "rank_gain": (650, 892, 996, (789, 810, 831, 852, 873)),
    "elo_gain":  (104, 383, 465, (1016, 1037, 1059, 1080, 1102)),
    "impact":    (650, 932, 1016, (1016, 1037, 1059, 1080, 1102)),
}


def month_label(period: date, *, short: bool = False) -> str:
    name = MONTHS[period.month - 1]
    return f"{name[:3] if short else name} {period.year}"


def parse_month(text: str) -> date:
    match = re.fullmatch(r"([a-zA-Z]+)\s+(\d{2}|\d{4})", text.strip())
    if match:
        name, year = match.groups()
        for i, full in enumerate(MONTHS, 1):
            if name.title() in (full, full[:3]):
                return date(int(year) + (2000 if len(year) == 2 else 0), i, 1)
    raise ValueError("Enter a month and year, for example Dec 2026.")


def month_options(records, query: str, today: date) -> list[str]:
    months = {played.replace(day=1) for record in records
              if (played := match_date(record)) is not None and played <= today}
    terms = query.casefold().split()
    return [month_label(period, short=True) for period in sorted(months, reverse=True)
            if all(term in month_label(period).casefold() for term in terms)][:25]


def rankings(rows: list[dict], *, specialist=False, unit_players=None) -> dict[str, list[tuple[str, str]]]:
    """Rank by unrounded values. Break a tie by service name, then player ID."""
    panels = {}
    for key in (SPECIALIST_PANELS if specialist else (*PANELS, "matches")):
        entries = []
        vehicle = key in VEHICLE_ROLES
        stat = "vehicles_destroyed" if vehicle else key
        eligible = (unit_players or {}).get(key, ())
        for row in rows:
            if vehicle and row["player_id"].strip().lower() not in eligible:
                continue
            if key == "kills_per_minute":
                if row["matches"] < 3 or not row["seconds"]:
                    continue
                value = row["kills"] * 60 / row["seconds"]
                label = f"{value:.2f}"
            else:
                value = row.get(stat)
                if value is None or (specialist and value <= 0):
                    continue
                label = f"{value:,}"
                if (specialist or key in ("combat", "support")) and row["score_matches"].get(stat, 0) < row["matches"]:
                    label += "*"
            entries.append((-value, row["name"].casefold(), row["player_id"], row["name"], label))
        panels[key] = [(name, label) for _, _, _, name, label in sorted(entries)[:5]]
    return panels


def rating_rankings(rows):
    panels = {}
    for field in RATING_PANELS:
        gain = field.endswith("_gain")
        eligible = [r for r in rows if r[field] is not None and (not gain or r[field] > 0)]
        direction = 1 if field == "rank" else -1
        eligible.sort(key=lambda r: (direction * r[field], r["name"].casefold(), r["player"]))
        prefix = "+" if gain else "#" if field == "rank" else ""
        panels[field] = [(r["name"], prefix + f"{r[field]:,.2f}".rstrip("0").rstrip(".")) for r in eligible[:5]]
    return panels


def caption(period: date, board: dict) -> str:
    lines = [f"**The Desert Rat  |  {month_label(period)}**",
             f"{board['imported']} of {board['recorded']} War Diary matches imported. "
             "KPM requires at least 3 matches. One Man Army shows each player’s best game."]
    if any(row["score_matches"][key] < row["matches"]
           for row in board["rows"] for key in ("combat", "support")):
        lines.append("Some combat or support scores are unavailable. An asterisk marks a partial total.")
    return "\n".join(lines)


def _asset(filename: str) -> Path:
    override = data_dir() / filename
    return override if override.is_file() else PROJECT_ROOT / "data" / filename


def render_poster(period: date, board: dict) -> bytes:
    return _render_page(period, rankings(board["rows"]), 1)


def render_ratings_poster(period: date, board: dict) -> bytes:
    return _render_page(period, rating_rankings(board["rows"]), 2)


def render_specialist_poster(period: date, board: dict, unit_players) -> bytes:
    return _render_page(period, rankings(board["rows"], specialist=True, unit_players=unit_players), 3)


def _render_page(period, entries, page):
    filename, expected, panels = {
        1: ("Vintage Rat Radio Poster1.png", (1122, 1402), PANELS),
        2: ("Page 2 Global Rankings.png", (1122, 1402), RATING_PANELS),
        3: ("Page 3 Specialist awards leaderboard poster.png", (1122, 1402), SPECIALIST_PANELS),
    }[page]
    with Image.open(_asset(filename)) as template:
        poster = template.convert("RGB")
    if poster.size != expected:
        raise ValueError(f"{filename} must be {expected[0]} by {expected[1]} pixels.")

    # Supersample only the lettering. Keep the original illustration pixel sharp.
    scale = 3
    body = ImageFont.truetype(_asset("BarlowCondensed-Bold.ttf"), 19 * scale)
    headline = ImageFont.truetype(_asset("Bangers-Regular.ttf"), 42 * scale)

    def print_text(text, x, y, width, height, *, centre=False, title=False, angle=0):
        font = headline if title else body
        text = " ".join(text.split())[:100] or "—"
        left, top, right, bottom = font.getbbox(text)
        if not title:
            # Reserve the same space below every baseline, even without a g, p or y.
            baseline = font.getmetrics()[0]
            top, bottom = baseline - 16 * scale, baseline + 4 * scale
        mask = Image.new("L", (max(1, right - left), max(1, bottom - top)))
        ImageDraw.Draw(mask).text((-left, -top), text, fill=255, font=font)
        factor = min(1 / scale, height / mask.height)
        if title and page == 1:
            factor = min(factor, width / mask.width)
        size = (max(1, min(width, round(mask.width * factor))), max(1, round(mask.height * factor)))
        mask = mask.resize(size, Image.Resampling.LANCZOS)
        if angle:
            mask = mask.rotate(angle, expand=True, resample=Image.Resampling.BICUBIC)
        pos = (round(x - mask.width / 2) if centre else x, round(y - mask.height / 2))
        poster.paste("#811911" if title else "#21170f", pos, mask)

    if page == 3:
        print_text(month_label(period).upper(), 601, 196, 241, 31, centre=True, title=True, angle=1.7)
    elif page == 2:
        print_text(month_label(period).upper(), 550, 201, 290, 31, centre=True, title=True, angle=2.1)
    else:
        print_text(month_label(period).upper(), 548, 200, 278, 31, centre=True, title=True, angle=3.1)
        # The supplied artwork labels only competitive games. Both match types count.
        draw = ImageDraw.Draw(poster)
        draw.polygon([(109, 278), (122, 244), (375, 233), (359, 266)], fill="#f6dfbc")
        print_text("COMPETITIVE & FRIENDLY", 242, 255, 225, 22, centre=True, title=True, angle=2.5)
        print_text("MOST MATCHES", 15, 1377, 138, 23, title=True)
        for i, (name, value) in enumerate(entries["matches"]):
            x = 164 + i * 191
            draw.line((x, 1363, x, 1391), fill="#8b5534", width=1)
            print_text(name, x + 9, 1377, 143, 18)
            print_text(value, x + 171, 1377, 30, 18, centre=True, title=True)
    for key, (start, end, centre, lines) in panels.items():
        leaders = entries[key]
        for index, y in enumerate(lines):
            name, value = leaders[index] if index < len(leaders) else ("—", "—")
            print_text(name, start, y, end - start, 18)
            print_text(value, centre, y, 108, 18, centre=True)

    output = io.BytesIO()
    poster.save(output, format="PNG")
    return output.getvalue()
