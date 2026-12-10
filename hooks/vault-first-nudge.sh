#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
# =============================================================================
# vault-first-nudge.sh - PreToolUse hook entry point (Grep|Glob|Bash)
# =============================================================================
# Reminds the agent to search the vault with OSB search, which skips _export/,
# .trash/ and backup copies, instead of plain grep/rg/find/Glob; and, when a
# Bash call writes a note through the shell, to use the file-edit tool (Write
# or Edit; apply_patch in Codex, Write in Cursor) so the write-time check runs.
# Wired into Claude Code by hooks.json, into Codex by
# scripts/setup_codex_hooks.py and into Cursor by scripts/setup_cursor_hooks.py.
# Never blocks: it exits 0 on every path and prints at most one JSON line. Off switch: OSB_VAULT_NUDGE=0 (write reminder only:
# OSB_VAULT_WRITE_NUDGE=0). The logic lives in vault_first_nudge.py beside this file.
#
# stdin (the PreToolUse payload) is handed to the Python half.
# =============================================================================

case "${OSB_VAULT_NUDGE:-1}" in 0|false|off|no) exit 0 ;; esac

HOOK_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOOK_PY="$HOOK_DIR/vault_first_nudge.py"
PAYLOAD=$(cat)

# Fast path: a working python3 runs the hook in one process start. The Python
# half exits 0 on every path, so a non-zero status here means the interpreter
# itself is broken (missing, or the Windows Store alias stub, #269).
if OUT=$(printf '%s' "$PAYLOAD" | python3 "$HOOK_PY" 2>/dev/null); then
  [ -n "$OUT" ] && printf '%s' "$OUT"
  exit 0
fi

# Slow path: find an interpreter by running each candidate, as the other hooks do.
# shellcheck source=../scripts/python-interpreter.sh
. "$HOOK_DIR/../scripts/python-interpreter.sh" 2>/dev/null || exit 0
PYTHON=$(osb_python) || exit 0

# Unquoted: PYTHON may be several words ("py -3", "uv run --no-project python").
# Whatever Python does, this hook never fails the call.
printf '%s' "$PAYLOAD" | $PYTHON "$HOOK_PY" 2>/dev/null || true
exit 0
