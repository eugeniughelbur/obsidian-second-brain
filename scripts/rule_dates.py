#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""rule_dates.py - say which dated rules in _CLAUDE.md are due for a keep-or-drop check.

A rules file only grows. A correction added in March to fix one bad week still
steers every session in December, long after its reason is gone, and nobody
re-reads a long manual to find it. A date on each rule makes its age visible.
This script reads those dates.

    rule_dates.py --path <vault or _CLAUDE.md> [--days 90] [--today YYYY-MM-DD]

A rule is a list line (`- `, `* `, `+ `, `1. `) outside code fences and
blockquotes. Its date is the newest stamp on the line: `added YYYY-MM-DD` or
`checked YYYY-MM-DD` anywhere on it, or a bare `(YYYY-MM-DD)` at its end. A rule
whose newest stamp is more than --days old is due. List lines under a
`## Corrections` heading with no stamp are listed as undated, because that
section is where dated corrections belong. Undated lines elsewhere are only
counted: most of `_CLAUDE.md` describes the vault rather than correcting it.

Read-only. When the owner says keep, the agent changes the stamp to
`(checked <today>)`. When the owner says drop, the agent deletes the line.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

LIST_LINE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.*\S)\s*$")
HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
KEYWORD_STAMP = re.compile(r"\b(?:added|checked)\s+(\d{4}-\d{2}-\d{2})\b", re.IGNORECASE)
BARE_STAMP = re.compile(r"\((\d{4}-\d{2}-\d{2})\)\s*$")
DEFAULT_DAYS = 90


def _date(value: str) -> dt.date | None:
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        return None


def stamp(line: str) -> dt.date | None:
    """The newest valid date stamp on the line, or None."""
    found = [_date(m.group(1)) for m in KEYWORD_STAMP.finditer(line)]
    bare = BARE_STAMP.search(line)
    if bare:
        found.append(_date(bare.group(1)))
    valid = [d for d in found if d is not None]
    return max(valid) if valid else None


def _is_corrections(heading: str) -> bool:
    return "correction" in heading.casefold()


def scan(text: str, today: dt.date, days: int) -> dict:
    due: list[dict] = []
    undated_corrections: list[dict] = []
    fresh = undated_other = 0
    section = ""
    has_corrections = False
    in_fence = False
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence or stripped.startswith(">"):
            continue
        heading = HEADING.match(line)
        if heading:
            if len(heading.group(1)) == 2:
                section = heading.group(2)
                has_corrections = has_corrections or _is_corrections(section)
            continue
        item = LIST_LINE.match(line)
        if not item:
            continue
        rule = item.group(1)
        when = stamp(rule)
        if when is None:
            if _is_corrections(section):
                undated_corrections.append({"line": number, "section": section, "text": rule})
            else:
                undated_other += 1
            continue
        age = (today - when).days
        if age > days:
            due.append({"line": number, "section": section, "text": rule,
                        "date": when.isoformat(), "age_days": age})
        else:
            fresh += 1
    due.sort(key=lambda r: -r["age_days"])
    return {
        "today": today.isoformat(),
        "days": days,
        "rules_dated": len(due) + fresh,
        "due": due,
        "fresh": fresh,
        "undated_corrections": undated_corrections,
        "undated_other": undated_other,
        "has_corrections_section": has_corrections,
    }


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Find _CLAUDE.md rules due for a keep-or-drop check")
    ap.add_argument("--path", required=True, help="vault root or the _CLAUDE.md file")
    ap.add_argument("--days", type=int, default=DEFAULT_DAYS,
                    help=f"a rule older than this is due (default {DEFAULT_DAYS})")
    ap.add_argument("--today", help="YYYY-MM-DD (tests); default: local date")
    args = ap.parse_args()

    target = Path(args.path).expanduser()
    if target.is_dir():
        target = target / "_CLAUDE.md"
    if not target.is_file():
        print(json.dumps({"file": str(target), "missing": True}, indent=2))
        return 0
    today = dt.date.fromisoformat(args.today) if args.today else dt.date.today()
    text = target.read_text(encoding="utf-8", errors="replace")
    report = {"file": str(target), "missing": False, **scan(text, today, args.days)}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
