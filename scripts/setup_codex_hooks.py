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

Only handlers this script installed are replaced. The toolkit config folder's
codex_hooks.json records their commands separately for each hooks.json.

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
from collections.abc import Callable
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


def merge_for_target(
    target: Path,
    state: dict,
    commands: list[str],
    merge_hooks: Callable[[dict, list[str], dict], dict],
) -> dict:
    """Update one installation in memory. The caller skips both writes on --dry-run."""
    config = read_json(target)
    key = os.path.normcase(target)
    targets = state.setdefault("targets", {})
    if not isinstance(targets, dict):
        raise ValueError("Invalid hook installation records; nothing changed")
    previous = targets.get(key, [])
    legacy = state.get("commands", [])
    for record in (previous, legacy):
        if not isinstance(record, list) or not all(isinstance(c, str) for c in record):
            raise ValueError("Invalid hook command list; nothing changed")

    # Older installers recorded a single pair of commands without a path. Only
    # adopt it where both generated entries match, including their matchers.
    if legacy and key not in targets:
        expected = merge_hooks({}, legacy, {})["hooks"]
        hooks = config.get("hooks", {})
        if not isinstance(hooks, dict):
            raise ValueError("Existing hooks must be a JSON object; nothing changed")
        matches = sum(
            isinstance(hooks.get(event), list) and entries[0] in hooks[event]
            for event, entries in expected.items()
        )
        if matches == len(legacy) == 2:
            previous = state.pop("commands")
        elif matches or not commands:
            raise ValueError(f"Cannot match the old installation to {target}; nothing changed")

    if commands:
        targets[key] = commands
    else:
        targets.pop(key, None)
    # Rebuild the full entries, including options. If the record is missing,
    # reinstalling still collapses exact duplicates of the current hooks.
    installed = merge_hooks({}, previous or commands, {})["hooks"]
    return merge_hooks(config, commands, installed)


def merge(config: dict, wanted: list[str], previous: dict) -> dict:
    """Remove the installed handlers, leaving siblings in the same matcher intact."""
    hooks = config.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError("Existing hooks must be a JSON object; nothing changed")
    for event, _, _ in HANDLERS:
        entries = hooks.get(event, [])
        if not isinstance(entries, list) or any(not isinstance(e, dict) for e in entries):
            raise ValueError(f"Invalid {event} hooks; nothing changed")
        for entry in entries[:]:
            handlers = entry.get("hooks", [])
            if not isinstance(handlers, list):
                raise ValueError(f"Invalid {event} handlers; nothing changed")
            # Compare one handler at a time, keeping its matcher and any custom fields.
            old = previous.get(event, [])
            kept = [h for h in handlers if {**entry, "hooks": [h]} not in old]
            if kept != handlers:
                if kept:
                    entry["hooks"] = kept
                else:
                    entries.remove(entry)
        if entries:
            hooks[event] = entries
        else:
            hooks.pop(event, None)
    for (event, matcher, _), command in zip(HANDLERS, wanted):
        entry = {"matcher": matcher, "hooks": [{"type": "command", "command": command}]}
        entries = hooks.setdefault(event, [])
        if entry not in entries:
            entries.append(entry)
    return config


def main(argv: list[str] | None = None) -> int:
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
        commands: list[str] = []
        if not args.remove:
            for _, _, script in HANDLERS:
                path = hooks_dir / script
                if not path.is_file():
                    print(f"error: {path} not found; nothing changed", file=sys.stderr)
                    return 1
                commands.append(command_for(path))
        config = merge_for_target(target, state, commands, merge)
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
    for (event, matcher, _), command in zip(HANDLERS, commands):
        print(f"  {event} {matcher}: {command}")
    print("Codex runs new or changed hooks only once trusted: run /hooks in Codex and trust both.")
    print("Then restart open Codex sessions.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
