#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""corrections.py - the wrong-answer log: every answer an agent got wrong from the vault.

An agent that answers from notes is sometimes wrong. A note is out of date,
search missed the right note, the agent misread it, or the fact was never
saved. Fixing the note fixes today. It does not stop the same mistake from
coming back after the next search change, model change or note rewrite. So each
correction is kept as one entry in one vault note, and each entry doubles as a
retrieval test case.

    corrections.py add   --vault V --question Q --wrong W --right R --cause C --gold PATH [--title T]
    corrections.py list  --vault V             JSON: entries, counts by cause, notes corrected 2+ times
    corrections.py cases --vault V [--out F]   JSONL cases for scripts/eval/retrieval_eval.py --cases F

The note is the single source of truth, and any agent can read it. Entries are
plain markdown under `## Entries`:

    ### 2026-12-06 - Invoice due day
    - question: When is the client invoice due?
    - wrong: The 15th of each month
    - right: The 20th of each month
    - cause: note-wrong
    - fixed-in: [[wiki/projects/Client invoicing]]
    - gold: wiki/projects/Client invoicing.md

`add` refuses a `--gold` note that does not exist. Fix or create the note that
holds the right answer first, then log the correction against it.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import osb_env  # noqa: E402
from note_io import NoteChangedError, read_exact, write_exact_if_unchanged  # noqa: E402

CAUSES = ("note-wrong", "search-miss", "misread", "missing")
LOG_NAME = "Corrections Log.md"
FIELDS = ("question", "wrong", "right", "cause", "fixed-in", "gold")
ENTRIES_HEADING = "## Entries"
ENTRY_HEAD = re.compile(r"^### (\d{4}-\d{2}-\d{2}) - (.+?)\s*$")
FIELD_LINE = re.compile(r"^- ([a-z-]+):[ \t]*(.*)$")
TITLE_MAX = 60

PREAMBLE = """\
This note lists every answer an agent got wrong from this vault, with the right \
answer and the note that now holds it. Before you answer a question on a topic \
listed here, read its entry: the right answer is on the `right` line and in the \
`gold` note. Each entry is also a retrieval test case. `scripts/corrections.py \
cases` turns the entries into cases for `scripts/eval/retrieval_eval.py`, so a \
mistake that comes back shows up as a failed case. A note named in 2 or more \
entries is a candidate for a dated rule in the `## Corrections` section of \
`_CLAUDE.md`. Written by `/obsidian-correct`, one entry per correction, newest last."""

CAUSES_LINE = (
    "Causes: `note-wrong` (a note stated the wrong fact), `search-miss` (the right "
    "note existed but search did not surface it), `misread` (the agent found the "
    "right note and read it wrong), `missing` (the fact was not in the vault)."
)


def _one_line(value: str) -> str:
    return " ".join(value.split())


def _norm(value: str) -> str:
    return _one_line(value).casefold()


def _today(arg: str | None) -> str:
    if arg:
        return dt.date.fromisoformat(arg).isoformat()
    return dt.date.today().isoformat()


def resolve_vault(arg: str | None) -> Path:
    raw = arg or osb_env.vault_path()
    if not raw:
        raise SystemExit("No vault: pass --vault or set OBSIDIAN_VAULT_PATH")
    vault = Path(raw).expanduser().resolve()
    if not vault.is_dir():
        raise SystemExit(f"vault path does not exist: {vault}")
    return vault


def default_log(vault: Path) -> str:
    """wiki-style concepts folder, or Knowledge/ in an Obsidian-style vault.

    Mirrors references/folder-map.md for the corrections-log type. A vault whose
    _CLAUDE.md names another folder passes --log instead."""
    if not (vault / "wiki").is_dir() and (vault / "Knowledge").is_dir():
        return f"Knowledge/{LOG_NAME}"
    return f"wiki/concepts/{LOG_NAME}"


def inside(vault: Path, rel: str) -> Path:
    """The vault path for `rel`, refusing anything that escapes the vault."""
    path = (vault / rel).resolve()
    try:
        path.relative_to(vault)
    except ValueError:
        raise SystemExit(f"path is outside the vault: {rel}") from None
    return path


def parse(text: str) -> list[dict[str, str]]:
    """Every `### YYYY-MM-DD - Title` block with its `- key: value` lines."""
    entries: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    in_fence = False
    for line in text.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
            current = None
            continue
        if in_fence:
            continue
        head = ENTRY_HEAD.match(line)
        if head:
            current = {"date": head.group(1), "title": head.group(2)}
            entries.append(current)
            continue
        if line.startswith("#"):
            current = None
            continue
        if current is not None:
            field = FIELD_LINE.match(line)
            if field and field.group(1) in FIELDS:
                current[field.group(1)] = field.group(2).strip()
    return entries


def render_entry(entry: dict[str, str]) -> str:
    lines = [f"### {entry['date']} - {entry['title']}"]
    lines += [f"- {key}: {entry[key]}" for key in FIELDS]
    return "\n".join(lines)


def new_note(today: str) -> str:
    return (
        "---\n"
        f"date: {today}\n"
        f"updated: {today}\n"
        "type: corrections-log\n"
        "entries: 0\n"
        "tags: [corrections-log, meta]\n"
        "ai-first: true\n"
        "---\n\n"
        "# Corrections Log\n\n"
        "## For future agent\n\n"
        f"{PREAMBLE}\n\n"
        f"{CAUSES_LINE}\n\n"
        f"{ENTRIES_HEADING}\n"
    )


def _set_frontmatter(text: str, key: str, value: str) -> str:
    """Replace `key:` inside the leading frontmatter block; leave the text alone otherwise."""
    if not text.startswith("---"):
        return text
    end = text.find("\n---", 3)
    if end == -1:
        return text
    head, rest = text[:end], text[end:]
    new_head, n = re.subn(rf"(?m)^{re.escape(key)}:.*$", f"{key}: {value}", head, count=1)
    return new_head + rest if n else text


def insert_entry(text: str, block: str) -> str:
    """Put the block at the end of `## Entries`, adding the heading if it is gone."""
    lines = text.splitlines()
    try:
        start = next(i for i, ln in enumerate(lines) if ln.strip() == ENTRIES_HEADING)
    except StopIteration:
        body = text.rstrip("\n")
        return f"{body}\n\n{ENTRIES_HEADING}\n\n{block}\n"
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")),
        len(lines),
    )
    before = lines[:end]
    while len(before) > start + 1 and not before[-1].strip():
        before.pop()
    after = lines[end:]
    out = before + ["", *block.splitlines()]
    if after:
        out += ["", *after]
    return "\n".join(out) + "\n"


def cmd_add(args: argparse.Namespace) -> int:
    vault = resolve_vault(args.vault)
    log_rel = args.log or default_log(vault)
    log_path = inside(vault, log_rel)
    gold_rel = Path(args.gold).as_posix()
    gold_path = inside(vault, gold_rel)
    if not gold_path.is_file():
        print(
            f"gold note not found: {gold_rel}. Fix or create the note that holds the "
            "right answer first, then log the correction against it.",
            file=sys.stderr,
        )
        return 2
    question, wrong, right = (_one_line(v) for v in (args.question, args.wrong, args.right))
    if not question or not right:
        print("--question and --right must not be empty", file=sys.stderr)
        return 2
    today = _today(args.today)
    title = _one_line(args.title or "") or question
    if len(title) > TITLE_MAX:
        title = title[: TITLE_MAX - 3].rstrip() + "..."
    entry = {
        "date": today,
        "title": title,
        "question": question,
        "wrong": wrong or "TBD",
        "right": right,
        "cause": args.cause,
        "fixed-in": f"[[{gold_rel[:-3] if gold_rel.endswith('.md') else gold_rel}]]",
        "gold": gold_rel,
    }

    original: str | None = None
    if log_path.exists():
        original = read_exact(log_path)
        if original is None:
            print(f"{log_rel} is not valid UTF-8; not rewriting it", file=sys.stderr)
            return 2
    text = original if original is not None else new_note(today)

    existing = parse(text)
    for old in existing:
        same = (
            _norm(old.get("question", "")) == _norm(question)
            and _norm(old.get("right", "")) == _norm(right)
            and old.get("gold", "") == gold_rel
        )
        if same:
            print(json.dumps({"added": False, "reason": "duplicate", "log": log_rel,
                              "entry": old}, ensure_ascii=False, indent=2))
            return 0

    text = insert_entry(text, render_entry(entry))
    count = len(parse(text))
    text = _set_frontmatter(text, "updated", today)
    text = _set_frontmatter(text, "entries", str(count))
    log_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        write_exact_if_unchanged(log_path, text, original)
    except NoteChangedError:
        print(f"{log_rel} changed while it was being updated; run add again", file=sys.stderr)
        return 3
    same_gold = sum(1 for e in parse(text) if e.get("gold") == gold_rel)
    print(json.dumps({"added": True, "log": log_rel, "entries": count, "entry": entry,
                      "corrections_for_this_note": same_gold}, ensure_ascii=False, indent=2))
    return 0


def summarize(vault: Path, log_rel: str) -> dict:
    log_path = inside(vault, log_rel)
    if not log_path.is_file():
        return {"log": log_rel, "exists": False, "count": 0, "entries": [],
                "by_cause": {}, "repeats": [], "missing_gold": []}
    text = log_path.read_text(encoding="utf-8", errors="replace")
    entries = parse(text)
    by_gold: dict[str, list[dict[str, str]]] = defaultdict(list)
    for e in entries:
        if e.get("gold"):
            by_gold[e["gold"]].append(e)
    repeats = [
        {"gold": gold, "count": len(group), "dates": [e["date"] for e in group],
         "titles": [e["title"] for e in group]}
        for gold, group in by_gold.items() if len(group) >= 2
    ]
    repeats.sort(key=lambda r: (-r["count"], r["gold"]))
    missing = sorted(g for g in by_gold if not (vault / g).is_file())
    return {
        "log": log_rel,
        "exists": True,
        "count": len(entries),
        "entries": entries,
        "by_cause": dict(Counter(e.get("cause", "unknown") for e in entries)),
        "repeats": repeats,
        "missing_gold": missing,
    }


def cmd_list(args: argparse.Namespace) -> int:
    vault = resolve_vault(args.vault)
    print(json.dumps(summarize(vault, args.log or default_log(vault)),
                     ensure_ascii=False, indent=2))
    return 0


def cmd_cases(args: argparse.Namespace) -> int:
    vault = resolve_vault(args.vault)
    report = summarize(vault, args.log or default_log(vault))
    cases, skipped = [], []
    for e in report["entries"]:
        question, gold = e.get("question", ""), e.get("gold", "")
        if not question or not gold or not (vault / gold).is_file():
            skipped.append(e.get("title", "?"))
            continue
        # The log quotes every question word for word, so search ranks it above
        # the note under test. "ignore" drops it before the gold rank is taken.
        cases.append({"q": question, "gold": [gold], "title": Path(gold).stem,
                      "ignore": [report["log"]], "source": "correction",
                      "date": e["date"]})
    body = "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in cases)
    if args.out:
        out = Path(args.out).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(body, encoding="utf-8", newline="\n")
    else:
        sys.stdout.write(body)
    note = f"Wrote {len(cases)} case(s) from {report['log']}"
    if skipped:
        note += f"; skipped {len(skipped)} with no question or a gold note that is gone: "
        note += ", ".join(skipped[:5])
    print(note, file=sys.stderr)
    return 0


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Wrong-answer log for the vault")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--vault", help="vault root (default: OBSIDIAN_VAULT_PATH)")
        p.add_argument("--log", help=f"vault-relative log note (default: wiki/concepts/{LOG_NAME})")

    a = sub.add_parser("add", help="append one correction")
    common(a)
    a.add_argument("--question", required=True, help="the question, in the words it was asked")
    a.add_argument("--wrong", required=True, help="the wrong answer the agent gave")
    a.add_argument("--right", required=True, help="the right answer, in the owner's words")
    a.add_argument("--cause", required=True, choices=CAUSES)
    a.add_argument("--gold", required=True, help="vault-relative note that now holds the answer")
    a.add_argument("--title", help="short entry title (default: the question)")
    a.add_argument("--today", help="YYYY-MM-DD (tests); default: local date")
    a.set_defaults(func=cmd_add)

    ls = sub.add_parser("list", help="print every entry as JSON")
    common(ls)
    ls.set_defaults(func=cmd_list)

    c = sub.add_parser("cases", help="write entries as retrieval-eval cases (JSONL)")
    common(c)
    c.add_argument("--out", help="file to write (default: stdout)")
    c.set_defaults(func=cmd_cases)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
