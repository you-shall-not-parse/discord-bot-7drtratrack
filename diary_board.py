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

# Name start, name end, value centre and the five row centres on the original
# 1024 x 1536 artwork. Each strip has slightly different printed ruling.
PANELS = {
    "kills":            (95, 365, 432, (498, 521, 545, 569, 593)),
    "deaths":           (595, 867, 935, (498, 521, 545, 569, 593)),
    "combat":           (95, 370, 435, (752, 775, 798, 821, 843)),
    "support":          (595, 869, 935, (752, 775, 798, 821, 843)),
    "matches":          (95, 368, 435, (995, 1017, 1040, 1062, 1084)),
    "kills_per_minute": (595, 873, 937, (995, 1017, 1040, 1062, 1084)),
    "best_kills":       (347, 780, 888, (1245, 1266, 1287, 1308, 1329)),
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


def rankings(rows: list[dict]) -> dict[str, list[tuple[str, str]]]:
    """Rank by unrounded values. Break a tie by service name, then player ID."""
    panels = {}
    for key in PANELS:
        entries = []
        for row in rows:
            if key == "kills_per_minute":
                if row["matches"] < 3 or not row["seconds"]:
                    continue
                value = row["kills"] * 60 / row["seconds"]
                label = f"{value:.2f}"
            else:
                value = row.get(key)
                if value is None:
                    continue
                label = f"{value:,}"
                if key in ("combat", "support") and row["score_matches"][key] < row["matches"]:
                    label += "*"
            entries.append((-value, row["name"].casefold(), row["player_id"], row["name"], label))
        panels[key] = [(name, label) for _, _, _, name, label in sorted(entries)[:5]]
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
    """Typeset the supplied poster without altering the source file."""
    with Image.open(_asset("Vintage Rat Radio Poster.png")) as template:
        poster = template.convert("RGB")
    if poster.size != (1024, 1536):
        raise ValueError("The Desert Rat poster must be 1024 by 1536 pixels.")

    # Supersample only the lettering. Keep the original illustration pixel sharp.
    scale = 3
    body = ImageFont.truetype(_asset("BarlowCondensed-Bold.ttf"), 23 * scale)
    headline = ImageFont.truetype(_asset("Bangers-Regular.ttf"), 34 * scale)

    def print_text(text, x, y, width, height, *, centre=False, title=False):
        font = headline if title else body
        text = " ".join(text.split())[:100] or "—"
        left, top, right, bottom = font.getbbox(text)
        mask = Image.new("L", (max(1, right - left), max(1, bottom - top)))
        ImageDraw.Draw(mask).text((-left, -top), text, fill=255, font=font)
        factor = min(1 / scale, height / mask.height, width / mask.width)
        mask = mask.resize((max(1, round(mask.width * factor)), max(1, round(mask.height * factor))),
                           Image.Resampling.LANCZOS)
        if title:
            mask = mask.rotate(4.2, expand=True, resample=Image.Resampling.BICUBIC)
        pos = (round(x - mask.width / 2) if centre else x, round(y - mask.height / 2))
        poster.paste("#811911" if title else "#21170f", pos, mask)

    print_text(month_label(period).upper(), 513, 199, 216, 27, centre=True, title=True)
    for key, leaders in rankings(board["rows"]).items():
        start, end, centre, lines = PANELS[key]
        for index, y in enumerate(lines):
            name, value = leaders[index] if index < len(leaders) else ("—", "—")
            height = 16 if key == "best_kills" else 17
            print_text(name, start, y, end - start, height)
            print_text(value, centre, y, 93, height, centre=True)

    output = io.BytesIO()
    poster.save(output, format="PNG")
    return output.getvalue()
