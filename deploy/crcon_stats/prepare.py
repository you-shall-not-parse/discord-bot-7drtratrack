"""Prepare a clean v12.4.0 public UI checkout, or patch a stock scoreboard view."""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def replace(text, old, new):
    if text.count(old) != 1:
        raise ValueError(f"Expected one v12.4.0 marker: {old!r}")
    return text.replace(old, new)


def backend(source):
    text = replace(source, "        maps = []\n        for record in res:",
                   "        clans = page_clans(sess, res)\n        maps = []\n        for record in res:")
    text = replace(text, '                    "player_stats": r["player_stats"],',
                   '                    "clan_match": clans.get(record.id),\n                    "player_stats": r["player_stats"],')
    text += "\n\n" + (HERE / "clans.py").read_text(encoding="utf-8")
    compile(text, "scoreboards.py", "exec")
    return text


def frontend(root):
    column = root / "src/pages/games/columns.tsx"
    marker = "  {\n    header: function WeekdayHeader()"
    text = replace(column.read_text(encoding="utf-8"), marker, """  {
    id: 'clan_match',
    header: () => <div className="dr-heading" title="At least 16 players per clan on the same side">
      Clans<small>ALLIES · AXIS</small>
    </div>,
    cell: ({row}) => <Clans teams={(row.original as ScoreboardMap & {clan_match?: MatchClans}).clan_match} />,
  },
""" + marker)
    text = replace(text, "'use client'", """'use client'
import { Clans, type MatchClans } from './Clans'""")
    column.write_text(text, encoding="utf-8")
    column.with_name("Clans.tsx").write_bytes((HERE / "Clans.tsx").read_bytes())
    css = root / "src/styles/globals.css"
    css.write_bytes(css.read_bytes() + b"\n" + (HERE / "style.css").read_bytes())
    index = root / "index.html"
    index.write_text(replace(index.read_text(encoding="utf-8"), "/background.webp",
                             "/7dr/crusaders.png"), encoding="utf-8")


if __name__ == "__main__":
    if sys.argv[1] == "frontend":
        frontend(Path(sys.argv[2]))
    elif sys.argv[1] == "backend":
        Path(sys.argv[3]).write_text(backend(Path(sys.argv[2]).read_text(encoding="utf-8")), encoding="utf-8")
    else:
        raise SystemExit("Choose frontend or backend")
