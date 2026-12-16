#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""Wire the write-time check and the vault-first reminder into Cursor hooks.

Cursor runs Claude Code hooks, the Claude Code plugin's hooks/hooks.json
included, while Settings -> Agents -> Third-Party Imports is on (the default),
mapping Bash to Shell and Write/Edit to Write. So with the Claude Code plugin
installed Cursor already runs both hooks, and this script writes nothing:
adding them again would show every warning twice (seen live). It is for
installs without the plugin (Agent Skills only), where nothing registered the
hooks in Cursor. It adds two entries to Cursor's own hooks file (camelCase
events in ~/.cursor/hooks.json, "version": 1):

- postToolUse on Write -> hooks/validate-ai-first.sh. Cursor sends every file
  write and edit as tool_name Write with an absolute tool_input.file_path, the
  payload the validator already reads.
- preToolUse on Shell -> hooks/vault-first-nudge.sh. Cursor sends shell
  commands as tool_name Shell with tool_input.command and an empty cwd; the
  reminder reads Shell like Bash and uses the workspace root for the cwd.

Both hooks warn and never block. Cursor passes their additionalContext reply
to the agent, and a hook that prints nothing lets the call through (checked
live against cursor-agent 2026.12.02). Cursor reloads hooks.json on save.

Only entries this script installed are replaced: their commands are recorded
in the toolkit config folder (cursor_hooks.json), the same way /crew setup
records its own. Other hooks in the file are left as they are.

Usage:
    python scripts/setup_cursor_hooks.py            # install or update
    python scripts/setup_cursor_hooks.py --dry-run  # print the result, write nothing
    python scripts/setup_cursor_hooks.py --remove   # take the two entries out
    python scripts/setup_cursor_hooks.py --force    # install even beside the plugin
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import osb_env  # noqa: E402  (depends on the sys.path insert above)
from setup_codex_hooks import command_for, read_json, write_atomic  # noqa: E402

STATE_FILE = "cursor_hooks.json"
VALIDATOR = "validate-ai-first.sh"
NUDGE = "vault-first-nudge.sh"
# (event, matcher, script, timeout in seconds). Matchers are regexes on the
# tool name; the timeouts match the Claude Code plugin's hooks/hooks.json.
HANDLERS = (
    ("postToolUse", "Write", VALIDATOR, 10),
    ("preToolUse", "Shell", NUDGE, 5),
)


PLUGIN_PREFIX = "obsidian-second-brain@"


def claude_plugin_installed(home: Path, env: dict | None = None) -> bool:
    """True when the Claude Code plugin is installed for this user.

    Looks under `~/.claude` and, when set, `$CLAUDE_CONFIG_DIR`: Claude Code keeps its
    plugins in the second when the variable is set. Both count, because this only decides
    whether Cursor can already see the plugin's hooks, and `--force` covers the rest.
    """
    configured = (os.environ if env is None else env).get("CLAUDE_CONFIG_DIR", "").strip()
    folders = [home / ".claude"]
    if configured:
        folders.append(Path(configured).expanduser())
    return any(_registry_has_plugin(f / "plugins" / "installed_plugins.json") for f in folders)


def _registry_has_plugin(path: Path) -> bool:
    try:
        plugins = json.loads(path.read_text(encoding="utf-8")).get("plugins", {})
    except (OSError, ValueError, AttributeError):
        return False
    return isinstance(plugins, dict) and any(
        isinstance(k, str) and k.startswith(PLUGIN_PREFIX) and v for k, v in plugins.items()
    )


def merge(config: dict, wanted: list[tuple[str, str, str, int]], previous: set[str]) -> dict:
    """Drop entries whose command is in `previous`, then add each wanted one once."""
    if config.get("version", 1) != 1:
        raise ValueError("Unsupported Cursor hooks version; nothing changed")
    config.setdefault("version", 1)
    hooks = config.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError("Existing hooks must be a JSON object; nothing changed")
    for event in {e for e, _, _, _ in HANDLERS}:
        entries = hooks.get(event, [])
        if not isinstance(entries, list) or any(not isinstance(e, dict) for e in entries):
            raise ValueError(f"Invalid {event} hooks; nothing changed")
        entries = [e for e in entries if e.get("command") not in previous]
        if entries:
            hooks[event] = entries
        else:
            hooks.pop(event, None)
    for event, matcher, command, timeout in wanted:
        entry = {"command": command, "matcher": matcher, "timeout": timeout}
        entries = hooks.setdefault(event, [])
        if entry not in entries:
            entries.append(entry)
    return config


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument(
        "--cursor-dir",
        help="folder holding hooks.json (default: ~/.cursor; a project's .cursor folder works too)",
    )
    ap.add_argument(
        "--hooks-dir",
        help="folder holding validate-ai-first.sh and vault-first-nudge.sh "
        "(default: the hooks/ folder beside this script's folder)",
    )
    ap.add_argument("--dry-run", action="store_true", help="print the new hooks.json, write nothing")
    ap.add_argument("--remove", action="store_true", help="remove the entries this script installed")
    ap.add_argument(
        "--force",
        action="store_true",
        help="install even when the Claude Code plugin is installed (Cursor then runs both)",
    )
    args = ap.parse_args(argv)

    if not args.remove and not args.force and claude_plugin_installed(Path.home()):
        print(
            "The Claude Code plugin is installed, and Cursor runs its hooks while "
            "Settings -> Agents -> Third-Party Imports is on (the default). Nothing "
            "written: adding them here too would show every warning twice. If that "
            "setting is off, rerun with --force."
        )
        return 0

    hooks_dir = Path(args.hooks_dir).expanduser() if args.hooks_dir else Path(__file__).resolve().parents[1] / "hooks"
    hooks_dir = hooks_dir.resolve()
    cursor_dir = Path(args.cursor_dir).expanduser() if args.cursor_dir else Path.home() / ".cursor"
    target = cursor_dir / "hooks.json"
    state_path = osb_env.config_dir() / STATE_FILE

    try:
        state = read_json(state_path)
        previous = set(state.get("commands", [])) if isinstance(state.get("commands", []), list) else set()
        wanted: list[tuple[str, str, str, int]] = []
        if not args.remove:
            for event, matcher, script, timeout in HANDLERS:
                path = hooks_dir / script
                if not path.is_file():
                    print(f"error: {path} not found; nothing changed", file=sys.stderr)
                    return 1
                wanted.append((event, matcher, command_for(path), timeout))
        # Also replace an identical command left by an earlier run without a state file.
        previous |= {c for _, _, c, _ in wanted}
        config = merge(read_json(target), wanted, previous)
    except (ValueError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    text = json.dumps(config, indent=2, ensure_ascii=False) + "\n"
    if args.dry_run:
        sys.stdout.write(text)
        return 0
    write_atomic(target, text)
    write_atomic(state_path, json.dumps({"commands": [c for _, _, c, _ in wanted]}, indent=2) + "\n")
    if args.remove:
        print(f"Removed the obsidian-second-brain entries from {target}.")
        return 0
    print(f"Wired into {target}:")
    for event, matcher, command, _ in wanted:
        print(f"  {event} {matcher}: {command}")
    print("Cursor reloads hooks.json on save; restart Cursor if the hooks do not show in its Hooks tab.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
