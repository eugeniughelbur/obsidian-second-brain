#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""Migrate a monolithic vault log.md into per-day files under Logs/.

Splits the original log.md by `## [YYYY-MM-DD]` headers (brackets optional)
into individual files named `Logs/YYYY-MM-DD.md`, each with proper AI-first
frontmatter. A header line that carries an entry (`## [YYYY-MM-DD] action |
Description`) is copied verbatim, not rewritten to the per-day `**HH:MM**` format,
because log.md recorded no time. Replaces the root log.md with a thin pointer
file that documents the new structure and ships the entry template.

Idempotent: skips dates whose target file already exists. Prints a summary.

Safety: log.md is only replaced with the pointer when EVERY dated section was
carried over. If any date was skipped because its target already existed, that
section still lives only in log.md, so overwriting it would destroy the sole
copy. In that case the original is left untouched and the run exits non-zero.

Text above the first dated header belongs to no day. Old `/obsidian-init` told
agents to start log.md with a header explaining the format, so most legacy logs
have some. Frontmatter and a lone `# ...` title are replaced by the pointer's
own; anything else is kept at the end of the pointer under
`## Preserved from the old log.md`. Re-run on an earlier pointer that has new
dated entries below it, only that preserved section is carried again.

Usage:
    python scripts/migrate_log.py --vault /path/to/vault [--dry-run]
"""
from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Iterator
from datetime import date as _date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from note_io import write_exact  # noqa: E402
from vault_folders import root_folder  # noqa: E402

# Keep Unicode spacing after ##, but never join a bare ## to the next line.
LOG_MARKER = re.compile(
    r"^ {0,3}(?P<fence>`{3,}|~{3,})(?P<info>.*)"
    r"|^##[^\S\r\n]+\[?(?P<date>\d{4}-\d{2}-\d{2})\]?(?P<entry>.*)"
    r"|^##[^\S\r\n]+Template[^\S\r\n]*\r?$",
    re.MULTILINE,
)

PER_DAY_FRONTMATTER = """---
type: log
date: {date}
ai-first: true
---

# Vault Operations - {date}

> For future agent: timestamped audit log of vault writes on this day. Append-only.

"""

ROOT_POINTER = """---
type: log-index
description: "Pointer to per-day vault operation logs under Logs/"
ai-first: true
---

# Vault Operation Log

> For future agent: vault operation history is split per-day under `Logs/YYYY-MM-DD.md`.
> Append today's entries to `Logs/{today}.md` (create the file if missing using the template below).
> Do not write entries into this file.

## Where to look

- **Today's writes** - `Logs/YYYY-MM-DD.md`
- **History** - `ls Logs/` then read the day(s) you need
- **Cross-day queries** - search `Logs/` directly, do not scan this file

## Per-day file template

When creating a new `Logs/YYYY-MM-DD.md`:

```markdown
---
type: log
date: YYYY-MM-DD
ai-first: true
---

# Vault Operations - YYYY-MM-DD

> For future agent: timestamped audit log of vault writes on this day. Append-only.

**HH:MM** - [Operation type]
- [What changed]
- [Files created/updated]
- [Linked items]
- [Notes]
```

Example entry:

```
**09:30** - Dev log for Project X
- Created Dev Logs/2026-05-06 - Project X.md
- Updated Projects/Project X.md with link to log
- Linked: [[Project X]]
```
"""


def _headers(text: str) -> Iterator[re.Match[str]]:
    """Yield date and template headers outside code, keeping offsets into the original log."""
    fence = ""
    fenced_dates: list[re.Match[str]] = []
    for match in LOG_MARKER.finditer(text):
        marker = match["fence"]
        if fence:
            # A closer uses the same character at least as many times, with no info string.
            if marker and marker.startswith(fence) and not match["info"].strip(" \t\r"):
                fence = ""
                fenced_dates.clear()
            elif match["date"]:
                fenced_dates.append(match)
        elif not marker:
            yield match
        elif marker.startswith("~") or "`" not in match["info"]:
            fence = marker
    # A fence that never closes would pull every later day into one file, so the dates
    # after it count. `## Template` still does not: it would drop the text below it.
    yield from fenced_dates


def split_log(text: str) -> dict[str, str]:
    """Return {date: body} for each `## [YYYY-MM-DD]` section in text.

    Handles both bare `## YYYY-MM-DD` and bracketed `## [YYYY-MM-DD] ...`
    formats. A header with text after the date is an entry in itself, so the
    line is kept with its body; a header with only a date is dropped.
    Stops a section at the next date header or at `## Template` (template
    section is dropped - it moves to the new root pointer file).
    """
    sections: dict[str, list[str]] = {}
    headers = []
    template_pos = len(text)
    for header in _headers(text):
        if header["date"]:
            headers.append(header)
        else:
            template_pos = min(template_pos, header.start())

    for i, m in enumerate(headers):
        date = m["date"]
        body_start = m.end()
        # Section ends at next date header or at the template marker
        next_header_pos = headers[i + 1].start() if i + 1 < len(headers) else len(text)
        body_end = min(next_header_pos, template_pos) if body_start < template_pos else next_header_pos
        entry_start = m.start() if m["entry"].strip() else body_start
        raw = text[entry_start:body_end]
        body = raw.strip()
        if body.startswith(("```", "~~~")):
            # The opening fence's indentation controls how its contents render.
            body = re.sub(r"\A(?:[ \t]*\r?\n)+", "", raw).rstrip()
        if body:
            sections.setdefault(date, []).append(body)

    # Concatenate duplicate-date sections (defensive - log.md may have repeats)
    return {date: "\n\n".join(parts) for date, parts in sections.items()}


PRESERVED_HEADING = "## Preserved from the old log.md"
PRESERVED_BLOCK = (
    f"{PRESERVED_HEADING}\n\n"
    "> Kept verbatim from log.md before the split. The instructions above replace any it gives.\n\n"
)
# A pointer from an earlier run, matched for any date. Agents still told to append
# to log.md can add dated entries below it, and a re-run must not nest it.
PREVIOUS_POINTER = re.compile(
    re.escape(ROOT_POINTER).replace(re.escape("{today}"), r"\d{4}-\d{2}-\d{2}")
)


def preamble_leftover(text: str) -> str:
    """Return user text above the first dated header, minus frontmatter and a lone `# ` title."""
    first = next((m for m in _headers(text) if m["date"]), None)
    pre = text[: first.start()] if first else ""
    previous = PREVIOUS_POINTER.match(pre)
    if previous:
        rest = pre[previous.end():].lstrip("\n")
        return rest.removeprefix(PRESERVED_BLOCK).rstrip()
    # An edited pointer (reformatted frontmatter, a hand edit, older wording, or a
    # lowercase logs/ folder) no longer matches the text, so it is found by its
    # identity instead: `type: log-index` in the frontmatter. Its body is replaced
    # by the new pointer; only the preserved section carries over.
    front = re.match(r"\A\ufeff?---\n(.*?\n)?---[ \t]*(?:\n|\Z)", pre, re.DOTALL)
    if front and re.search(r"^type:\s*[\"']?log-index[\"']?\s*$", front.group(1) or "", re.M):
        _, found, rest = pre.partition(PRESERVED_BLOCK)
        return rest.rstrip() if found else ""
    # Frontmatter only counts on line 1, as in Obsidian.
    pre = re.sub(r"\A---\n(?:.*?\n)?---[ \t]*(?:\n|\Z)", "", pre, count=1, flags=re.DOTALL)
    # Drop blank lines at either end but keep the first line's indentation.
    pre = re.sub(r"\A(?:[ \t]*\n)+", "", pre).rstrip()
    title, _, rest = pre.partition("\n")
    if re.match(r"#\s", title):
        pre = re.sub(r"\A(?:[ \t]*\n)+", "", rest)
    return pre


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    # --path is the convention across every other script; accept both so a
    # wrapper passing --path does not break silently on this one.
    ap.add_argument("--vault", "--path", dest="vault", required=True, type=Path,
                    help="Path to vault root")
    ap.add_argument("--dry-run", action="store_true", help="Print actions without writing")
    args = ap.parse_args()

    vault: Path = args.vault.resolve()
    log_path = vault / "log.md"
    logs_name = root_folder(vault, "Logs")
    logs_dir = vault / logs_name

    if not log_path.is_file():
        print(f"error: {log_path} not found", file=sys.stderr)
        return 1

    text = log_path.read_text(encoding="utf-8-sig")
    sections = split_log(text)

    if not sections:
        print("error: no `## [YYYY-MM-DD]` sections found in log.md - nothing to migrate", file=sys.stderr)
        return 1

    newest = max(sections.keys())
    # The pointer tells future agent where TODAY's entries go, so it must carry
    # the current date, not the last date found in the legacy log. Using `newest`
    # here silently directed every future write into a stale day's file.
    today = _date.today().isoformat()
    print(f"Found {len(sections)} dated section(s): {min(sections)} ... {newest}")

    if not args.dry_run:
        logs_dir.mkdir(exist_ok=True)

    written = skipped = 0
    for date, body in sorted(sections.items()):
        target = logs_dir / f"{date}.md"
        if target.exists():
            print(f"  skip   {logs_name}/{date}.md (exists)")
            skipped += 1
            continue
        content = PER_DAY_FRONTMATTER.format(date=date) + body + "\n"
        if args.dry_run:
            print(f"  would write {logs_name}/{date}.md ({len(body)} chars)")
        else:
            write_exact(target, content)
            print(f"  wrote  {logs_name}/{date}.md")
        written += 1

    # A skipped date was never carried over anywhere, so log.md still holds the
    # only copy of that section. Replacing it with the pointer would delete it.
    if skipped:
        print(
            f"\n{skipped} date(s) already existed under {logs_name}/ and were NOT migrated.\n"
            "log.md is unchanged - it still holds the only copy of those sections.\n"
            "Resolve the collisions (merge or rename the existing files), then re-run.",
            file=sys.stderr,
        )
        print(f"Done. {written} file(s) written, {skipped} skipped. log.md left intact.")
        return 1

    # The space in "Dev Logs/" keeps the example entry's dev-log path as it is.
    pointer = re.sub(r"(?<!Dev )Logs/", f"{logs_name}/", ROOT_POINTER.format(today=today))
    leftover = preamble_leftover(text)
    if leftover:
        pointer += f"\n{PRESERVED_BLOCK}{leftover}\n"
        verb = "would keep" if args.dry_run else "kept"
        print(f"  {verb} text above the first dated header under '{PRESERVED_HEADING}'")
    if args.dry_run:
        print(f"  would replace log.md with pointer ({len(pointer)} chars)")
    else:
        write_exact(log_path, pointer)
        print("  wrote  log.md (pointer)")

    print(f"\nDone. {written} file(s) written, {skipped} skipped.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
