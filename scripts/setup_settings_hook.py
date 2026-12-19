#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""Register the SessionStart context hook and the vault-first PreToolUse nudge in
~/.claude/settings.json, or $CLAUDE_CONFIG_DIR/settings.json when that variable is set
(idempotent).

install.sh calls this for the skill / manual install so slash commands get the skill
root published into context, exactly as the plugin install does on its own. Without it,
a skill-installed command has no way to locate its bundled scripts.

Safe to re-run: it adds the hook only when an equivalent one is absent, refreshes the
path if the skill moved, and never touches unrelated settings. If settings.json is not
valid JSON it prints a manual instruction and exits 0 rather than clobbering the file.
"""
from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import osb_env  # noqa: E402  (depends on the sys.path insert above)

# The hook is registered at the canonical skill-install location (a symlink or a direct
# clone that install.sh sets up), not the repo clone path, so it stays valid if the repo
# lives elsewhere. The hook resolves its own real path at runtime, so this is enough.
# The .sh wrapper, not the .py. `python3` is the Microsoft Store App Execution
# Alias on a stock Windows install: it exists, prints nothing, exits non-zero, so
# the hook injected nothing and said nothing (#269). The wrapper resolves an
# interpreter that runs before handing over.
# Without that link (Windows with no Developer Mode cannot create it), the hooks beside
# this script are registered, or every session would call files that do not exist.
SKILL_HOOKS = osb_env.claude_dir() / "skills" / "obsidian-second-brain" / "hooks"
if not SKILL_HOOKS.is_dir():
    SKILL_HOOKS = Path(__file__).resolve().parents[1] / "hooks"
HOOK_PATH = SKILL_HOOKS / "load_vault_context.sh"


def hook_command(path: Path) -> str:
    """The hook command as the shell that runs it will read it.

    Claude Code hands a command hook to a shell, Git Bash on Windows. str(path) is
    C:\\Users\\... there, and Git Bash reads every backslash as an escape, so the hook
    failed with "No such file or directory" at every session start (#281); an unquoted
    path with a space splits in two on any platform. Forward slashes run in Git Bash, and
    shlex.quote leaves an ordinary POSIX path exactly as str() wrote it, so an entry
    registered on macOS or Linux before this change still reads as unchanged.
    """
    return shlex.quote(path.as_posix())


HOOK_CMD = hook_command(HOOK_PATH)

# The vault-first nudge: a PreToolUse reminder, on Grep, Glob and Bash calls that
# search the vault, to use OSB search instead (it skips _export/, .trash/ and
# backup copies), and on Bash calls that write a note, to use Write or Edit so the
# write-time check runs. Never blocks; OSB_VAULT_NUDGE=0 turns it off.
NUDGE_PATH = SKILL_HOOKS / "vault-first-nudge.sh"
NUDGE_CMD = hook_command(NUDGE_PATH)
NUDGE_MATCHER = "Grep|Glob|Bash"


def register(settings: dict) -> tuple[dict, str]:
    """Add or refresh the load_vault_context SessionStart hook. Pure: no I/O."""
    hooks = settings.setdefault("hooks", {})
    session_start = hooks.setdefault("SessionStart", [])
    for group in session_start:
        for h in group.get("hooks", []):
            # Matched without the extension so an entry registered before #269
            # (`python3 <...>/load_vault_context.py`) is found and rewritten, not
            # left in place next to a second, working one.
            if "load_vault_context" in h.get("command", ""):
                if h["command"] == HOOK_CMD:
                    return settings, "unchanged"
                h["command"] = HOOK_CMD
                return settings, "refreshed"
    session_start.append({"matcher": "", "hooks": [{"type": "command", "command": HOOK_CMD}]})
    return settings, "added"


def register_nudge(settings: dict) -> tuple[dict, str]:
    """Add or refresh the vault-first PreToolUse hook. Pure: no I/O."""
    hooks = settings.setdefault("hooks", {})
    pre_tool = hooks.setdefault("PreToolUse", [])
    for group in pre_tool:
        for h in group.get("hooks", []):
            if "vault-first-nudge" in h.get("command", ""):
                if h["command"] == NUDGE_CMD:
                    return settings, "unchanged"
                h["command"] = NUDGE_CMD
                return settings, "refreshed"
    pre_tool.append({"matcher": NUDGE_MATCHER,
                     "hooks": [{"type": "command", "command": NUDGE_CMD, "timeout": 5}]})
    return settings, "added"


def settings_path(env: dict | None = None) -> Path:
    """Claude Code's user settings file: under `$CLAUDE_CONFIG_DIR` when set, else `~/.claude`.

    A session started with `CLAUDE_CONFIG_DIR` loads nothing from `~/.claude`, so a hook
    registered there never runs. HOOK_PATH and NUDGE_PATH use the skill
    link install.sh puts in the same folder.
    """
    return osb_env.claude_dir(env) / "settings.json"


def main() -> int:
    path = settings_path()
    if not path.is_absolute():
        print(f"error: CLAUDE_CONFIG_DIR must be an absolute path or start with ~/ (got {path.parent})",
              file=sys.stderr)
        return 1
    path.parent.mkdir(parents=True, exist_ok=True)

    if path.is_file():
        try:
            settings = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, ValueError):
            print("  settings.json is not valid JSON - add this SessionStart hook manually:")
            print(f"    {HOOK_CMD}")
            print("  And this PreToolUse hook (matcher Grep|Glob|Bash, timeout 5):")
            print(f"    {NUDGE_CMD}")
            return 0
    else:
        settings = {}

    settings, action = register(settings)
    settings, nudge_action = register_nudge(settings)
    path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    print(f"  SessionStart context hook {action} in {path}.")
    print(f"  Vault-first PreToolUse nudge {nudge_action} in {path} (off: OSB_VAULT_NUDGE=0).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
