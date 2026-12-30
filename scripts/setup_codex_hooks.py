#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""Wire the write-time check and the vault-first reminder into Codex hooks.

Claude Code gets both hooks from the plugin's hooks/hooks.json. Codex has the
same hook system (PreToolUse / PostToolUse, configured in $CODEX_HOME/hooks.json,
default ~/.codex/hooks.json), but nothing registered them there, so a note Codex
wrote was never checked when it was written. This script adds two handlers:

- PostToolUse on apply_patch -> hooks/validate-ai-first.sh. Codex sends the
  edit as patch text in tool_input.command; the validator reads every file the
  patch adds or updates and warns on each note that breaks the AI-first rule.
- PreToolUse on Bash -> hooks/vault-first-nudge.sh. Codex sends shell commands
  as tool_name Bash with tool_input.command and cwd, the payload the reminder
  already reads, so the search and shell-write reminders work unchanged.

Both hooks warn and never block. Codex runs a new or changed hook only after
the user trusts it: run /hooks in Codex once after this script.

The toolkit config folder's codex_hooks.json records commands separately for
each hooks.json. Updating or removing a handler matches its command even if
its matcher or timeout has changed.

Usage:
    python scripts/setup_codex_hooks.py            # install or update
    python scripts/setup_codex_hooks.py --dry-run  # print the result, write nothing
    python scripts/setup_codex_hooks.py --remove   # take the two handlers out
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import osb_env  # noqa: E402  (depends on the sys.path insert above)

STATE_FILE = "codex_hooks.json"
VALIDATOR = "validate-ai-first.sh"
NUDGE = "vault-first-nudge.sh"
# (event, matcher, script). Matchers are regexes on the tool name.
HANDLERS = (
    ("PostToolUse", "^apply_patch$", VALIDATOR),
    ("PreToolUse", "^Bash$", NUDGE),
)


def configure_output() -> None:
    """Windows pipes may default to a code page that cannot print a resolved path."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")


def codex_home(override: str | None) -> Path:
    if override:
        return Path(override).expanduser()
    if os.environ.get("CODEX_HOME"):
        return Path(os.environ["CODEX_HOME"]).expanduser()
    return Path.home() / ".codex"


def command_for(script: Path) -> str:
    parts = ["bash", str(script)]
    return subprocess.list2cmdline(parts) if os.name == "nt" else shlex.join(parts)


def read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8") or "{}")
    if not isinstance(data, dict):
        raise ValueError(f"{path} is not a JSON object; nothing changed")
    return data


def write_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        Path(tmp).replace(path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def update_commands(state: dict, target: Path, commands: list[str]) -> set[str]:
    """Record this file's commands in memory and return the commands to replace."""
    key = os.path.normcase(target)
    targets = state.setdefault("targets", {})
    if not isinstance(targets, dict):
        raise ValueError("Invalid hook installation records; nothing changed")

    # Older installers stored one list without a path. Other files may still need it.
    previous = targets.get(key, state.get("commands", []))
    if not isinstance(previous, list) or not all(isinstance(c, str) for c in previous):
        raise ValueError("Invalid hook command list; nothing changed")
    if commands:
        targets[key] = commands
    else:
        targets.pop(key, None)
    # Also replace identical commands left by a run without a state file.
    return set(previous).union(commands)


def merge(config: dict, wanted: list[tuple[str, str, str]], previous: set[str]) -> dict:
    """Drop handlers whose command is in `previous`, then add each wanted one once."""
    hooks = config.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError("Existing hooks must be a JSON object; nothing changed")
    for event in {e for e, _, _ in HANDLERS}:
        entries = hooks.get(event, [])
        if not isinstance(entries, list) or any(not isinstance(e, dict) for e in entries):
            raise ValueError(f"Invalid {event} hooks; nothing changed")
        for entry in entries[:]:
            handlers = entry.get("hooks", [])
            if not isinstance(handlers, list):
                raise ValueError(f"Invalid {event} handlers; nothing changed")
            kept = [h for h in handlers if not (isinstance(h, dict) and h.get("command") in previous)]
            if kept != handlers:
                if kept:
                    entry["hooks"] = kept
                else:
                    entries.remove(entry)
        if entries:
            hooks[event] = entries
        else:
            hooks.pop(event, None)
    for event, matcher, command in wanted:
        entry = {"matcher": matcher, "hooks": [{"type": "command", "command": command}]}
        entries = hooks.setdefault(event, [])
        if entry not in entries:
            entries.append(entry)
    return config


def main(argv: list[str] | None = None) -> int:
    configure_output()
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--codex-home", help="Codex config folder (default: $CODEX_HOME or ~/.codex)")
    ap.add_argument(
        "--hooks-dir",
        help="folder holding validate-ai-first.sh and vault-first-nudge.sh "
        "(default: the hooks/ folder beside this script's folder)",
    )
    ap.add_argument("--dry-run", action="store_true", help="print the new hooks.json, write nothing")
    ap.add_argument("--remove", action="store_true", help="remove the handlers this script installed")
    args = ap.parse_args(argv)

    hooks_dir = Path(args.hooks_dir).expanduser() if args.hooks_dir else Path(__file__).resolve().parents[1] / "hooks"
    hooks_dir = hooks_dir.resolve()
    target = (codex_home(args.codex_home) / "hooks.json").resolve()
    state_path = osb_env.config_dir() / STATE_FILE

    try:
        state = read_json(state_path)
        wanted: list[tuple[str, str, str]] = []
        if not args.remove:
            for event, matcher, script in HANDLERS:
                path = hooks_dir / script
                if not path.is_file():
                    print(f"error: {path} not found; nothing changed", file=sys.stderr)
                    return 1
                wanted.append((event, matcher, command_for(path)))
        previous = update_commands(state, target, [c for _, _, c in wanted])
        config = merge(read_json(target), wanted, previous)
    except (ValueError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    text = json.dumps(config, indent=2, ensure_ascii=False) + "\n"
    if args.dry_run:
        sys.stdout.write(text)
        return 0
    write_atomic(target, text)
    write_atomic(state_path, json.dumps(state, indent=2) + "\n")
    if args.remove:
        print(f"Removed the obsidian-second-brain handlers from {target}.")
        return 0
    print(f"Wired into {target}:")
    for event, matcher, command in wanted:
        print(f"  {event} {matcher}: {command}")
    print("Codex runs new or changed hooks only once trusted: run /hooks in Codex and trust both.")
    print("Then restart open Codex sessions.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
