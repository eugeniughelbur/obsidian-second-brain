#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""chat_replies.py - what the owner said back to the agent, across all past chats.

A correction the owner never saved lives only in the chat where it was made. The
next chat repeats the mistake, the owner repeats the correction, and no note
shows the pattern. `/obsidian-learn chats` reads the chats themselves. This
script does the part a model should not pay for: it turns gigabytes of
transcripts into a short text listing of the owner's own words.

    chat_replies.py list [--days 30] [--cwd DIR] [--vault V] [--out DIR]
    chat_replies.py around <chat>@<YYYY-MM-DDTHH:MM> [--vault V]

`list` writes one or more batch files and prints JSON that names them. A line is
`<chat> <HH:MM> <text>` under a `## <date>` heading. Text the owner sent word
for word more than once is one line with its count. `around` prints one reply
with the agent message before it, so a finding is checked before it is shown.

No word list decides what counts as a correction. A list of phrases misses
typos and seven of the eight languages the commands support, so the agent
reads every reply instead.

Left out: chats nobody replied in (headless runs), messages from other agents
and from automations, pasted text, attachments, quoted lines, tool output and
thinking. Secrets are redacted. Sources are the Claude Code transcripts on this
computer and the copies `/obsidian-save` keeps in `raw/sessions/`, which outlive
the 30 days Claude Code keeps a transcript. The vault is never written.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import osb_env  # noqa: E402
import session_archive as sa  # noqa: E402

DEFAULT_DAYS = 30
TEXT_CHARS = 240  # 9 in 10 replies are shorter; the rest keep their opening
BATCH_CHARS = 60_000  # about 15,000 tokens, one comfortable read for a subagent
BEFORE_CHARS = 1500

_NOT_TYPED = re.compile(
    r"<pasted_content\b[^>]*>.*?</pasted_content\b[^>]*>|<t3_context\b[^>]*>.*?</t3_context>", re.S)
_ATTACHMENT = re.compile(r"\[(?:Attached|User attached|Image)\b[^\]\n]*\]")
_LINK = re.compile(r"https?://\S+")
_COMMAND = re.compile(r"/[\w:-]+")
_ARCHIVED_TURN = re.compile(
    r"^\*\*(User|Agent|Other agent|Automation)\*\* \((\d{4}-\d{2}-\d{2} \d{2}:\d{2})?\)( \(continued\))?$",
    re.M)
_ROLES = {label: role for role, label in sa.ROLE_LABELS.items()}


def own_words(text: str) -> str:
    """The part of a user message the owner typed, on one line, or ""."""
    text = _ATTACHMENT.sub("", _NOT_TYPED.sub("", text.replace(sa.QUEUED_NOTE, "")))
    kept = [line for line in text.splitlines() if not line.lstrip().startswith(">")]
    text = _LINK.sub("<link>", " ".join(" ".join(kept).split()))
    if _COMMAND.fullmatch(text) or not text.replace("<link>", "").strip():
        return ""
    return text


def _when(stamp: str) -> dt.datetime | None:
    """Local time of a turn. Archived turns already carry local time."""
    if len(stamp) == 16:
        try:
            return dt.datetime.fromisoformat(stamp)
        except ValueError:
            return None
    local = sa._local(stamp)
    return local.replace(tzinfo=None) if local else None


def read_archive(sessions: Path, chat_id: str = "") -> list[dict]:
    """Chats kept in raw/sessions/, each rebuilt from its parts."""
    parts: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for path in sorted(sessions.glob(f"*({chat_id}*.md" if chat_id else "*.md")):
        text = path.read_text(encoding="utf-8", errors="replace")
        session = re.search(r'^session_id: "?([^"\n]+)"?$', text, re.M)
        if session:
            part = re.search(r"^part: (\d+)$", text, re.M)
            parts[session.group(1)].append((int(part.group(1)) if part else 1, text))
    chats = []
    for session_id, texts in parts.items():
        turns: list[dict] = []
        cwd = ""
        for _, text in sorted(texts):
            folder = re.search(r"^> \*\*Folder:\*\* (.+)$", text, re.M)
            cwd = cwd or (folder.group(1) if folder else "")
            marks = list(_ARCHIVED_TURN.finditer(text))
            for mark, after in zip(marks, [*marks[1:], None]):
                body = text[mark.end():after.start() if after else len(text)].strip()
                if mark.group(3) and turns:
                    turns[-1]["text"] += body
                else:
                    turns.append({"role": _ROLES[mark.group(1)], "time": mark.group(2) or "",
                                  "text": body})
        chats.append({"session_id": session_id, "cwd": cwd, "turns": turns})
    return chats


def load_chats(vault: Path | None, since: dt.datetime | None, chat_id: str = ""
               ) -> tuple[list[dict], dict]:
    """Every readable chat once. The transcript wins over its archived copy.

    `chat_id` opens only the files named after that chat: reading all of them
    takes seconds, and `around` runs several times per review.
    """
    chats: dict[str, dict] = {}
    unreadable = 0
    projects = sa.claude_projects_dir()
    for path in sorted(projects.glob(f"*/{chat_id}*.jsonl")) if projects.is_dir() else []:
        try:
            # A file last written before the window holds nothing inside it.
            if since and dt.datetime.fromtimestamp(path.stat().st_mtime) < since:
                continue
            chat = sa.read_claude_code(path)
        except OSError:
            unreadable += 1
            continue
        known = chats.get(chat["session_id"])
        if not known or len(chat["turns"]) > len(known["turns"]):
            chats[chat["session_id"]] = chat
    archived = 0
    if vault and (vault / sa.SESSIONS_DIR).is_dir():
        for chat in read_archive(vault / sa.SESSIONS_DIR, chat_id):
            if chat["session_id"] not in chats:
                chats[chat["session_id"]] = chat
                archived += 1
    return list(chats.values()), {"unreadable": unreadable, "from_archive": archived}


def _answered(turns: list[dict]) -> bool:
    """True when a person wrote back after the agent spoke. A headless run never does."""
    agent_spoke = False
    for turn in turns:
        if turn["role"] == "user" and agent_spoke and own_words(turn["text"]):
            return True
        agent_spoke = agent_spoke or turn["role"] == "agent"
    return False


def _inside(folder: str, root: Path) -> bool:
    return bool(folder) and (Path(folder) == root or root in Path(folder).parents)


def collect(chats: list[dict], since: dt.datetime | None, root: Path | None = None) -> list[dict]:
    """The owner's replies in time order: chat, when, text."""
    rows = []
    for chat in chats:
        if (root and not _inside(chat["cwd"], root)) or not _answered(chat["turns"]):
            continue
        for turn in chat["turns"]:
            when = _when(turn["time"])
            if turn["role"] != "user" or when is None or (since and when < since):
                continue
            text = sa.redact(own_words(turn["text"]))[0]
            if text:
                rows.append({"chat": chat["session_id"][:8], "when": when, "text": text})
    return sorted(rows, key=lambda r: (r["when"], r["chat"]))


def render(rows: list[dict]) -> tuple[str, list[str]]:
    """(listing of repeated texts, one block per remaining reply's day)."""
    same: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        # Digits are folded so a numbered template counts as one text.
        same[re.sub(r"\d+", "#", row["text"].casefold())].append(row)
    repeated = sorted((g for g in same.values() if len(g) > 1),
                      key=lambda g: (-len({r["when"].date() for r in g}), -len(g)))
    lines = []
    for group in repeated:
        days = sorted({r["when"].date().isoformat() for r in group})
        last = group[-1]
        # Every date, not a range: a theme is counted in days across several lines.
        lines.append(f"{len(group)}x on {' '.join(days)}, last "
                     f"{last['chat']}@{last['when']:%Y-%m-%dT%H:%M}: {_cut(last['text'])}")
    once = {id(g[0]) for g in same.values() if len(g) == 1}
    by_day: dict[str, list[str]] = defaultdict(list)
    for row in rows:
        if id(row) in once:
            by_day[row["when"].date().isoformat()].append(
                f"{row['chat']} {row['when']:%H:%M} {_cut(row['text'])}")
    return "\n".join(lines), [f"## {day}\n" + "\n".join(v) for day, v in by_day.items()]


def _cut(text: str) -> str:
    return text if len(text) <= TEXT_CHARS else text[:TEXT_CHARS].rstrip() + " [...]"


def batches(repeated: str, days: list[str], limit: int) -> list[str]:
    """Pack whole days into texts of about `limit` characters. A busy day is split."""
    blocks = [f"## Sent more than once, word for word\n{repeated}"] if repeated else []
    blocks += days
    out: list[str] = []
    current = ""
    for block in blocks:
        head, *lines = block.split("\n")
        if current and len(current) + len(block) > limit:
            out.append(current)
            current = ""
        current += head + "\n"
        for line in lines:
            if len(current) + len(line) > limit:
                out.append(current)
                current = f"{head} (continued)\n"
            current += line + "\n"
        current += "\n"
    return out + [current] if current.strip() else out


def around(chats: list[dict], ref: str) -> str | None:
    """One reply and the agent message before it, both redacted."""
    chat_id, _, stamp = ref.partition("@")
    found = []
    for chat in chats:
        if not chat["session_id"].startswith(chat_id):
            continue
        before = ""
        for turn in chat["turns"]:
            when = _when(turn["time"])
            if turn["role"] == "agent":
                before = turn["text"]
            elif turn["role"] == "user" and when and f"{when:%Y-%m-%dT%H:%M}" == stamp:
                found.append(f"AGENT, just before:\n{sa.redact(before)[0][-BEFORE_CHARS:]}\n\n"
                             f"OWNER, {stamp}:\n{sa.redact(turn['text'])[0][:BEFORE_CHARS]}")
    return "\n\n---\n\n".join(found) or None


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="List the owner's replies across past agent chats")
    sub = ap.add_subparsers(dest="action", required=True)
    ls = sub.add_parser("list", help="write the replies to batch files, print JSON")
    ls.add_argument("--days", type=int, default=DEFAULT_DAYS,
                    help=f"how far back to read, 0 for everything (default {DEFAULT_DAYS})")
    ls.add_argument("--cwd", type=Path, help="only chats started in this folder or below it")
    ls.add_argument("--out", type=Path, help="folder for the batch files (default: a new private one)")
    near = sub.add_parser("around", help="print one reply with the agent message before it")
    near.add_argument("ref", help="<chat>@<YYYY-MM-DDTHH:MM>, as printed by list")
    for parser in (ls, near):
        parser.add_argument("--vault", type=Path, help="vault root (default: OBSIDIAN_VAULT_PATH)")
    args = ap.parse_args()

    configured = args.vault or osb_env.vault_path()
    vault = Path(configured).expanduser() if str(configured or "") else None

    if args.action == "around":
        chat_id = args.ref.partition("@")[0]
        if not re.fullmatch(r"[\w-]{4,}", chat_id):
            ap.error(f"{args.ref!r} is not <chat>@<YYYY-MM-DDTHH:MM>")
        text = around(load_chats(vault, None, chat_id)[0], args.ref)
        if text is None:  # a transcript can hold a chat its file is not named after
            text = around(load_chats(vault, None)[0], args.ref)
        print(text or f"error: no reply at {args.ref}", file=sys.stdout if text else sys.stderr)
        return 0 if text else 2

    since = None
    if args.days > 0:
        first = dt.date.today() - dt.timedelta(days=args.days)
        since = dt.datetime.combine(first, dt.time())
    chats, counts = load_chats(vault, since)
    root = args.cwd.expanduser().resolve() if args.cwd else None
    rows = collect(chats, since, root)
    report = {
        "status": "ok" if rows else "empty",
        "since": since.date().isoformat() if since else None,
        "first": rows[0]["when"].date().isoformat() if rows else None,
        "last": rows[-1]["when"].date().isoformat() if rows else None,
        "replies": len(rows),
        "days_with_replies": len({r["when"].date() for r in rows}),
        "chats": len({r["chat"] for r in rows}),
        **counts,
        "files": [],
    }
    if rows:
        # mkdtemp is readable by the owner only: the listing is private chat text.
        folder = args.out or Path(tempfile.mkdtemp(prefix="osb-chat-replies-"))
        folder.mkdir(parents=True, exist_ok=True)
        for i, text in enumerate(batches(*render(rows), BATCH_CHARS), start=1):
            path = folder / f"replies-{i:02d}.md"
            path.write_text(text, encoding="utf-8")
            report["files"].append(str(path))
        report["folder"] = str(folder)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
