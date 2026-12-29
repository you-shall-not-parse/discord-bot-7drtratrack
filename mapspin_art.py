"""7DR's map reel. The last animation frame is also the permanent result card."""
from __future__ import annotations

import random
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from data_paths import data_path

DELAYS = (100, 100, 120, 140, 160, 200, 250, 330, 440, 600, 850, 1200)
GOLD, CREAM, DARK = "#F6C85F", "#FFF4DC", "#18211C"


@dataclass(frozen=True)
class Draw:
    name: str
    midpoint: str | None
    assignments: tuple[tuple[str, str], ...]


def choose(pool, objectives, teams, *, mid, sides, host):
    name = random.choice(pool)
    point = random.choice(objectives[name]) if mid else None
    fields = []
    if sides:
        allies, axis = random.sample(teams, 2)
        fields.extend([("Allies", allies), ("Axis", axis)])
    if host:
        fields.append(("Server host", random.choice(teams)))
    return Draw(name, point, tuple(fields))


def reel(options, winner):
    if len(options) == 1:
        return [winner]
    names = [winner]
    while len(names) <= len(DELAYS):
        cycle = random.sample(options, len(options))
        if cycle[0] == names[-1]:
            cycle.reverse()
        names.extend(cycle)
    return names[:len(DELAYS) + 1][::-1]


def render(pool, objectives, result):
    title = ImageFont.truetype(data_path("Bangers-Regular.ttf", ensure_dir=False), 63)
    label = ImageFont.truetype(data_path("BarlowCondensed-Bold.ttf", ensure_dir=False), 23)
    frames, durations, images = [], [], {}

    def frame(name, text, heading, progress, final):
        if name not in images:
            slug = name.lower().replace(" ", "").replace(".", "")
            path = Path(data_path("taf_maps", slug + "-day.webp", ensure_dir=False))
            with Image.open(path) as source:
                images[name] = ImageOps.fit(source.convert("RGB"), (720, 405), centering=(0.5, 0.15))
        card = images[name].copy()
        pen = ImageDraw.Draw(card, "RGBA")

        def write(x, y, value, font, width, colour=CREAM, anchor="lm"):
            while font.getlength(value) > width and font.size > 10:
                font = font.font_variant(size=font.size - 1)
            pen.text((x, y), value, font=font, fill=colour, anchor=anchor)

        pen.polygon([(0, 0), (212, 0), (190, 45), (0, 45)], fill=DARK)
        pen.polygon([(212, 0), (220, 0), (198, 45), (190, 45)], fill=GOLD)
        write(18, 21, "7DR  /  MAP SPIN", label, 170)
        pen.rectangle((0, 286, 720, 405), fill=(15, 23, 19, 242))
        pen.rectangle((0, 286, round(719 * progress), 289), fill=GOLD)
        write(24, 314, heading, label, 492, GOLD)
        write(696, 314, "SELECTED" if final else "DRAWING", label, 145, CREAM, "rm")
        write(24, 364, text.upper(), title, 663)
        if final and result.assignments:
            pen.rectangle((0, 200, 720, 285), fill=(15, 23, 19, 218))
            width = 720 / len(result.assignments)
            for i, (role, team) in enumerate(result.assignments):
                x = width * (i + 0.5)
                if i:
                    pen.line((i * width, 215, i * width, 270), fill="#788170", width=2)
                write(x, 222, role.upper(), label, width - 18, GOLD, "mm")
                write(x, 256, team, label.font_variant(size=34), width - 20, CREAM, "mm")
        return card

    maps = reel(pool, result.name)
    for i, name in enumerate(maps, 1):
        frames.append(frame(name, name, "MAP", i / len(maps), i == len(maps) and not result.midpoint))
    durations.extend([*DELAYS[:len(maps)-1], 1400 if result.midpoint else 2000])
    if result.midpoint:
        points = reel(objectives[result.name], result.midpoint)
        for i, point in enumerate(points, 1):
            frames.append(frame(result.name, point, result.name.upper() + "  /  MIDPOINT",
                                i / len(points), i == len(points)))
        durations.extend([*DELAYS[:len(points)-1], 2000])
    still = BytesIO()
    frames[-1].save(still, "PNG")
    still.seek(0)
    if len(frames) == 1:
        return None, still, 0
    animation = BytesIO()
    frames[0].save(animation, "GIF", save_all=True, append_images=frames[1:],
                   duration=durations, optimize=False)
    animation.seek(0)
    return animation, still, sum(durations) / 1000
