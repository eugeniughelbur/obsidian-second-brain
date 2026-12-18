#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
# =============================================================================
# obsidian-idle-save.sh - Stop + SessionEnd hook: save an idle chat to the vault
# =============================================================================
# The vault only learns what a session did when someone runs /obsidian-save.
# Forget to, and the next session starts blind. This hook saves for you: after
# a reply, if the chat then stays quiet for OBSIDIAN_IDLE_SAVE_SECONDS (default
# 300), a headless Claude saves the new part of the chat to the vault. When a
# session ends it saves at once.
#
# TRUST CAVEAT: like obsidian-bg-agent.sh, the save writes to the vault
# UNATTENDED with --dangerously-skip-permissions by default. Setting
# OBSIDIAN_IDLE_SAVE_PROTECT_TAGS switches idle save to per-run file rules
# with dontAsk. Either way the hook is OPT-IN and ships
# INERT. It does nothing unless OBSIDIAN_IDLE_SAVE_ENABLED=1 is set in the env
# section of ~/.claude/settings.json, and a vault path is configured. setup.sh
# never sets the flag. See hooks/idle-save.hook.example.json.
#
# This file is the cheap gate. Claude Code runs it after EVERY reply, so when
# the flag is off it must exit before starting anything else. The work lives in
# obsidian_idle_save.py beside it.
#
# stdin (the hook payload) passes straight through to the Python half.
# =============================================================================

[[ "${OBSIDIAN_IDLE_SAVE_ENABLED:-0}" != "1" ]] && exit 0
# The headless save itself runs Claude, which fires this hook again.
[[ -n "${OBSIDIAN_IDLE_SAVE_CHILD:-}" ]] && exit 0

HOOK_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# The hook ships beside scripts/ in every install that can run it (plugin root,
# skill checkout, dist/claude-code), so it sources the shared resolver instead
# of carrying an inline copy.
# shellcheck source=../scripts/python-interpreter.sh
. "$HOOK_DIR/../scripts/python-interpreter.sh" || exit 0

PYTHON=$(osb_python) || {
  printf 'obsidian-second-brain: idle save is on but no working Python was found (tried python3, python, py -3, uv run). Nothing was saved.\n' >&2
  exit 0
}

# Unquoted: PYTHON may be several words ("py -3", "uv run --no-project python").
exec $PYTHON "$HOOK_DIR/obsidian_idle_save.py"
