# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""Writes AI-first research notes to the Obsidian vault.

Each note follows the AI-first vault rule:
1. Self-contained context
2. "For future agent" preamble
3. Rich frontmatter
4. Recency markers per claim
5. Sources preserved verbatim
6. Mandatory wikilinks
7. Confidence levels (where applicable)
"""

import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import yaml

from .config import VAULT_PATH

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from note_io import read_exact, write_exact_if_unchanged  # noqa: E402
from sweep_non_ascii import clean_markdown_text  # noqa: E402
from vault_folders import root_folder  # noqa: E402
from vault_scan import split_frontmatter  # noqa: E402

# Subfolder routing per command (relative to vault root, under Research/)
SUBFOLDERS = {
    "x-read":      Path("Research") / "X-reads",
    "x-pulse":     Path("Research") / "X-pulse",
    "research":    Path("Research") / "Web",
    "research-deep": Path("Research") / "Deep",
    "youtube":     Path("Research") / "YouTube",
    "podcast":     Path("Research") / "Podcasts",
}


def command_folder(command: str) -> Path:
    """Absolute folder for a command's notes, in the vault's own spelling of Research/."""
    root, *rest = SUBFOLDERS[command].parts
    return VAULT_PATH.joinpath(root_folder(VAULT_PATH, root), *rest)


def slugify(text: str, max_len: int = 80) -> str:
    text = text.strip().lower()
    text = re.sub(r"[^\w\s-]", "", text)
    text = re.sub(r"[\s_]+", " ", text).strip()
    text = re.sub(r"\s+", " ", text)
    return text[:max_len].strip().rstrip(" -")


def filename_for(command: str, topic: str) -> str:
    date = datetime.now().strftime("%Y-%m-%d")
    slug = slugify(topic) or "untitled"
    return f"{date} - {slug}.md"


def _same_source(command: str, fields: dict[str, Any], previous: str) -> bool:
    """A repeated title alone does not identify a video or podcast episode."""
    header, _ = split_frontmatter(previous)
    try:
        # Compare identifiers as text, even when a topic looks like a date or number.
        old = yaml.load(header, Loader=yaml.BaseLoader)
    except yaml.YAMLError:
        return False
    if not isinstance(old, dict) or old.get("type") != command:
        return False
    key = "topic"
    if command == "youtube":
        key = "video-id"
    elif command == "podcast":
        if fields.get("guid") and old.get("feed-url") != fields.get("feed-url"):
            return False
        key = "guid" if fields.get("guid") else "episode-url"
    return bool(fields.get(key)) and old.get(key) == fields[key]


def write_note(command: str, topic: str, frontmatter: dict[str, Any], body: str) -> Path:
    """Refresh a matching source or choose a free filename. Return the absolute path."""
    if command not in SUBFOLDERS:
        raise ValueError(f"Unknown command: {command}")
    folder = command_folder(command)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / filename_for(command, topic)

    fm_lines = ["---"]
    for k, v in frontmatter.items():
        fm_lines.append(_yaml_kv(k, v))
    fm_lines.append("---")
    fm_text = "\n".join(fm_lines)

    full = f"{fm_text}\n\n{clean_markdown_text(body.strip())}\n"
    # UTF-8 by name, here and in the two appenders below: the platform default
    # on Windows is the ANSI code page, where a note carrying a character the
    # page cannot encode (a CJK word, on a Western-European system) failed to
    # save and one it can encode was saved as bytes Obsidian reads as mojibake.
    candidate = path
    number = 1
    while True:
        try:
            with candidate.open("x", encoding="utf-8") as note:
                note.write(full)
            return candidate
        except FileExistsError:
            previous = read_exact(candidate)
            if previous is not None and _same_source(command, frontmatter, previous):
                write_exact_if_unchanged(candidate, full, expected=previous)
                return candidate
            number += 1
            candidate = path.with_stem(f"{path.stem} ({number})")


def _yaml_kv(key: str, value: Any) -> str:
    if isinstance(value, list):
        if not value:
            return f"{key}: []"
        items = "\n".join(f"  - {_yaml_scalar(v)}" for v in value)
        return f"{key}:\n{items}"
    if isinstance(value, dict):
        items = "\n".join(f"  {k}: {_yaml_scalar(v)}" for k, v in value.items())
        return f"{key}:\n{items}"
    return f"{key}: {_yaml_scalar(value)}"


def _yaml_scalar(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    s = str(v)
    if any(c in s for c in [":", "#", "\n", '"', "'", "[", "]", "{", "}"]) or s.strip() != s:
        return _quoted(s)
    return s if not s or _safe_unquoted(s) else _quoted(s)


def _quoted(s: str) -> str:
    # The backslash goes first: the later escapes add backslashes of their own.
    for char, escape in (("\\", "\\\\"), ('"', '\\"'), ("\n", "\\n"), ("\r", "\\r"), ("\t", "\\t")):
        s = s.replace(char, escape)
    return f'"{s}"'


def _safe_unquoted(s: str) -> bool:
    """False when YAML cannot read `s` without quotes, or reads another word.

    One value like `*NEW* update` makes every field of the note unreadable.
    Dates and numbers stay unquoted, so Obsidian keeps their property type.
    """
    try:
        got = yaml.safe_load(f"k: {s}")["k"]
    except (yaml.YAMLError, ValueError):  # ValueError: a date such as 2026-13-45
        return False
    return got == s or not (got is None or isinstance(got, bool))


def obsidian_uri(note_path: Path) -> str:
    """Build an obsidian://open?... URI that opens this note directly in Obsidian."""
    vault_name = VAULT_PATH.name
    rel = note_path.relative_to(VAULT_PATH)
    file_no_ext = str(rel).removesuffix(".md")
    return f"obsidian://open?vault={quote(vault_name)}&file={quote(file_no_ext)}"


def print_save_links(note_path: Path, file=None) -> None:
    """Print save confirmation with clickable Obsidian + VS Code links to the saved note.

    Also auto-opens the note in Obsidian unless disabled via RESEARCH_AUTOOPEN=0.
    """
    import os
    import subprocess
    import sys
    out = file or sys.stderr
    rel = note_path.relative_to(VAULT_PATH)
    uri = obsidian_uri(note_path)
    print(f"\n💾 Saved: {rel}", file=out)
    print(f"   📖 Open in Obsidian: {uri}", file=out)
    print(f"   ✏️  Open in VS Code:  code \"{note_path}\"", file=out)

    # Auto-open in Obsidian by default. Disable with RESEARCH_AUTOOPEN=0.
    if os.environ.get("RESEARCH_AUTOOPEN", "1") != "0":
        try:
            import platform
            # Platform-aware open: `open` on macOS, `xdg-open` on Linux,
            # `cmd /c start "" <uri>` on Windows (the empty "" is the window title).
            open_cmd = {
                "Darwin": ["open", uri],
                "Linux": ["xdg-open", uri],
                "Windows": ["cmd", "/c", "start", "", uri],
            }.get(platform.system(), ["open", uri])
            subprocess.run(open_cmd, check=False, timeout=5)
        except Exception:
            pass  # auto-open is a nice-to-have, never block the save flow


def append_to_log(operation_summary: str) -> bool:
    """Append one operation-log line per _CLAUDE.md rules. Returns True if appended.

    The vault's own convention decides where, as the MCP server's
    _append_log_line does: a per-day `Logs/YYYY-MM-DD.md` when `Logs/` exists
    (as /obsidian-init creates it, leaving log.md a pointer), else a dated
    section in log.md.

    A log that is not UTF-8 (one an earlier Windows run wrote in its code page)
    is left exactly as it is, as append_to_daily does: UTF-8 bytes appended to
    it would leave a file that decodes correctly as neither encoding. The
    refusal is said on stderr, so a run that saved its note but changed no log
    does not look like a silent success.
    """
    now = datetime.now()
    date = now.strftime("%Y-%m-%d")
    logs = VAULT_PATH / root_folder(VAULT_PATH, "Logs")
    if logs.is_dir():
        log_path = logs / f"{date}.md"
        entry = f"**{now.strftime('%H:%M')}** - research-toolkit | {operation_summary}\n"
    else:
        log_path = VAULT_PATH / "log.md"
        entry = f"\n## [{date}] research-toolkit | {operation_summary}\n"
    if log_path.exists():
        try:
            log_path.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            print(
                f"[vault] {log_path.name} is not UTF-8 - left untouched, nothing appended. "
                "Re-save it as UTF-8 once (see the README FAQ) and re-run.",
                file=sys.stderr,
            )
            return False
    elif logs.is_dir():
        log_path.write_text(
            f"---\ntype: log\ndate: {date}\nai-first: true\n---\n\n# {date}\n\n", encoding="utf-8"
        )
    with log_path.open("a", encoding="utf-8") as f:
        f.write(entry)
    return True


def append_to_daily(summary_md: str) -> bool:
    """Append a research summary to today's daily note. Returns True if appended.

    Both reasons for not appending - no daily note for today, or a daily note
    that is not UTF-8 - are said on stderr, since callers ignore the return
    value and the research note itself has already been saved by then.
    """
    date = datetime.now().strftime("%Y-%m-%d")
    daily_path = VAULT_PATH / "wiki" / "daily" / f"{date}.md"
    if not daily_path.exists():
        print(
            f"[vault] no daily note at {daily_path.relative_to(VAULT_PATH)} - "
            "research summary not appended (the research note itself is saved).",
            file=sys.stderr,
        )
        return False
    try:
        current = daily_path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        # Not UTF-8 (a note an earlier Windows run rewrote in its code page):
        # leave it as it is rather than rewrite it lossily, as note_io's rule says.
        print(
            f"[vault] {daily_path.name} is not UTF-8 - left untouched, research summary "
            "not appended. Re-save it as UTF-8 once (see the README FAQ) and re-run.",
            file=sys.stderr,
        )
        return False
    block = f"\n### Research - {datetime.now().strftime('%H:%M')}\n\n{summary_md.strip()}\n"
    if "## 🌙 Evening Review" in current:
        new = current.replace("## 🌙 Evening Review", f"{block}\n---\n\n## 🌙 Evening Review", 1)
    else:
        new = current + block
    daily_path.write_text(new, encoding="utf-8")
    return True
