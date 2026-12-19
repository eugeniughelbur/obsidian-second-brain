#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
# setup.sh - obsidian-second-brain one-command installer
#
# Usage:
#   bash ~/.claude/skills/obsidian-second-brain/scripts/setup.sh "/path/to/your/vault"
#
# What it does:
#   1. Validates the vault path
#   2. Adds OBSIDIAN_VAULT_PATH to ~/.claude/settings.json ($CLAUDE_CONFIG_DIR when set)
#   3. Wires the PostCompact background agent hook
#   4. Makes the hook script executable
#   5. Registers slash commands in ~/.claude/commands/ ($CLAUDE_CONFIG_DIR when set)
#   6. Configures the MCP server for Claude Code (optional)

set -euo pipefail

SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# Home for config and Claude Code state (OSB_HOME, OSB_WIN): USERPROFILE on
# Windows shells, HOME elsewhere. See scripts/platform-home.sh.
. "$SKILL_DIR/scripts/platform-home.sh"
osb_platform_home
# Claude Code's config folder: $CLAUDE_CONFIG_DIR when set, else ~/.claude.
osb_claude_dir
CLAUDE_CONFIG="$OSB_CLAUDE_DIR"
SETTINGS="$CLAUDE_CONFIG/settings.json"
HOOK_SCRIPT="$SKILL_DIR/hooks/obsidian-bg-agent.sh"
# The .sh wrapper, not the .py: it resolves an interpreter that actually runs
# before handing over, which the bare `python3` name does not do on Windows (#269).
SESSION_HOOK="$SKILL_DIR/hooks/load_vault_context.sh"
osb_env_file
ENV_FILE="$OSB_ENV_FILE"

# ── helpers ──────────────────────────────────────────────────────────────────

green()  { printf '\033[0;32m%s\033[0m\n' "$1"; }
yellow() { printf '\033[0;33m%s\033[0m\n' "$1"; }
red()    { printf '\033[0;31m%s\033[0m\n' "$1"; }
# A path as the shell that runs the hook will read it: quoted when it needs to be, as
# shlex.quote does in setup_settings_hook.py, so a path with a space stays one word.
shell_quote() {
  case "$1" in
    *[!A-Za-z0-9_@%+=:,./-]*) printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\"'\"'/g")" ;;
    *) printf '%s' "$1" ;;
  esac
}
step()   { printf '\n\033[1m%s\033[0m\n' "$1"; }

if ! command -v jq >/dev/null 2>&1; then
  red "Error: jq is required (it edits $SETTINGS safely)."
  echo "Install it: brew install jq   |   sudo apt install jq   |   https://jqlang.github.io/jq/"
  exit 1
fi

# ── vault path ───────────────────────────────────────────────────────────────

VAULT="${1:-}"
if [[ -z "$VAULT" ]]; then
  red "Error: vault path required."
  echo "Usage: bash scripts/setup.sh \"/path/to/your/vault\""
  exit 1
fi

VAULT="${VAULT/#\~/$HOME}"  # expand leading ~

if [[ ! -d "$VAULT" ]]; then
  red "Error: vault directory not found: $VAULT"
  echo "No vault yet? Create one first:"
  echo "  uv run python \"$SKILL_DIR/scripts/bootstrap_vault.py\" --path \"$VAULT\" --name \"Your Name\""
  echo "then re-run this setup."
  echo "Create it first or check the path."
  exit 1
fi

echo ""
echo "obsidian-second-brain setup"
echo "==========================="
echo "Vault: $VAULT"
echo "Skill: $SKILL_DIR"
echo ""

# ── make hook executable ──────────────────────────────────────────────────────

step "1. Making hook scripts executable..."
chmod +x "$HOOK_SCRIPT"
[[ -f "$SESSION_HOOK" ]] && chmod +x "$SESSION_HOOK"
green "   Done - $HOOK_SCRIPT"
green "   Done - $SESSION_HOOK"

# ── ensure settings.json exists ───────────────────────────────────────────────

step "2. Updating $SETTINGS..."

if [[ ! -f "$SETTINGS" ]]; then
  mkdir -p "$CLAUDE_CONFIG"
  echo "{}" > "$SETTINGS"
  echo "   Created $SETTINGS"
fi

# Validate JSON
if ! jq empty "$SETTINGS" 2>/dev/null; then
  red "Error: $SETTINGS contains invalid JSON. Fix it first."
  exit 1
fi

# ── add env var ───────────────────────────────────────────────────────────────

jq --arg vault "$VAULT" '
  .env = (.env // {}) | .env.OBSIDIAN_VAULT_PATH = $vault
' "$SETTINGS" > "$SETTINGS.tmp" && mv "$SETTINGS.tmp" "$SETTINGS"

green "   OBSIDIAN_VAULT_PATH set"

# Wire the vault path into the research toolkit .env so standalone runs resolve it
if [ -f "$ENV_FILE" ]; then
  # umask 077 on the rewrite: the temp file is created fresh, so under a default
  # umask the mv silently replaced install.sh's 0600 with 0644 and exposed every
  # API key in this file to any other account on the machine. Same pattern as
  # integrations/telegram-journal/setup.sh, plus an explicit chmod as a backstop.
  ( umask 077
    VAULT="$VAULT" awk '
      /^OBSIDIAN_VAULT_PATH=/ { print "OBSIDIAN_VAULT_PATH=" ENVIRON["VAULT"]; done=1; next }
      { print }
      END { if (!done) print "OBSIDIAN_VAULT_PATH=" ENVIRON["VAULT"] }
    ' "$ENV_FILE" > "$ENV_FILE.tmp" ) && mv "$ENV_FILE.tmp" "$ENV_FILE" && chmod 600 "$ENV_FILE"
  green "   OBSIDIAN_VAULT_PATH written to research .env"
fi

# ── add PostCompact hook ──────────────────────────────────────────────────────

HOOK_CMD="$(shell_quote "$HOOK_SCRIPT")"

# Matched on the script name, like the two hooks below: the path in an existing entry
# may be unquoted, from a clone since moved, or spelled another way on Windows
# (C:\, C:/, /c/), and a second entry would run the agent twice.
EXISTING=$(jq -r '
  .hooks.PostCompact // [] |
  .[].hooks // [] |
  .[].command // ""
' "$SETTINGS" 2>/dev/null | grep -F "obsidian-bg-agent" || true)

if [[ -n "$EXISTING" ]]; then
  if [[ "$EXISTING" == "$HOOK_CMD" ]]; then
    yellow "   PostCompact hook already configured - skipping"
  else
    jq --arg cmd "$HOOK_CMD" '
      .hooks.PostCompact = [
        .hooks.PostCompact[]? |
        .hooks = [
          .hooks[]? |
          if ((.command // "") | contains("obsidian-bg-agent"))
          then .command = $cmd else . end
        ]
      ]
    ' "$SETTINGS" > "$SETTINGS.tmp" && mv "$SETTINGS.tmp" "$SETTINGS"
    green "   PostCompact hook path refreshed"
  fi
else
  jq --arg cmd "$HOOK_CMD" '
    .hooks = (.hooks // {}) |
    .hooks.PostCompact = (.hooks.PostCompact // []) + [{
      "matcher": "",
      "hooks": [{
        "type": "command",
        "command": $cmd,
        "timeout": 10,
        "async": true
      }]
    }]
  ' "$SETTINGS" > "$SETTINGS.tmp" && mv "$SETTINGS.tmp" "$SETTINGS"
  green "   PostCompact hook registered (inert by default)"
  echo "      Background agent is OPT-IN - it writes unattended, so it ships off."
  echo "      To enable: set OBSIDIAN_BG_AGENT_ENABLED=1 in the env section of"
  echo "      $SETTINGS. See hooks/postcompact.hook.example.json."
fi

# ── add SessionStart hook ────────────────────────────────────────────────────

SESSION_HOOK_CMD="$(shell_quote "$SESSION_HOOK")"

# Matched on the script name, not the whole command: an install made before #269
# registered `python3 <...>/load_vault_context.py`, and that is exactly the
# command that silently does nothing on Windows. Finding it means upgrading it,
# not skipping it and not adding a second entry beside the dead one.
EXISTING_SESSION=$(jq -r '
  .hooks.SessionStart // [] |
  .[].hooks // [] |
  .[].command // ""
' "$SETTINGS" 2>/dev/null | grep -F "load_vault_context" || true)

if [[ -n "$EXISTING_SESSION" ]]; then
  if [[ "$EXISTING_SESSION" == "$SESSION_HOOK_CMD" ]]; then
    yellow "   SessionStart hook already configured - skipping"
  else
    jq --arg cmd "$SESSION_HOOK_CMD" '
      .hooks.SessionStart = [
        .hooks.SessionStart[]? |
        .hooks = [
          .hooks[]? |
          if ((.command // "") | contains("load_vault_context"))
          then .command = $cmd else . end
        ]
      ]
    ' "$SETTINGS" > "$SETTINGS.tmp" && mv "$SETTINGS.tmp" "$SETTINGS"
    green "   SessionStart hook updated to the interpreter-resolving wrapper"
  fi
else
  jq --arg cmd "$SESSION_HOOK_CMD" '
    .hooks = (.hooks // {}) |
    .hooks.SessionStart = (.hooks.SessionStart // []) + [{
      "matcher": "",
      "hooks": [{
        "type": "command",
        "command": $cmd
      }]
    }]
  ' "$SETTINGS" > "$SETTINGS.tmp" && mv "$SETTINGS.tmp" "$SETTINGS"
  green "   SessionStart hook wired (injects _CLAUDE.md once per session)"
fi

# ── add vault-first PreToolUse nudge ─────────────────────────────────────────
# Reminds the agent, on Grep/Glob/Bash calls that search the vault, to use OSB
# search (it skips _export/, .trash/ and backup copies). Never blocks.

NUDGE_HOOK="$SKILL_DIR/hooks/vault-first-nudge.sh"
[[ -f "$NUDGE_HOOK" ]] && chmod +x "$NUDGE_HOOK"
NUDGE_CMD="$(shell_quote "$NUDGE_HOOK")"

EXISTING_NUDGE=$(jq -r '
  .hooks.PreToolUse // [] |
  .[].hooks // [] |
  .[].command // ""
' "$SETTINGS" 2>/dev/null | grep -F "vault-first-nudge" || true)

if [[ -n "$EXISTING_NUDGE" ]]; then
  if [[ "$EXISTING_NUDGE" == "$NUDGE_CMD" ]]; then
    yellow "   PreToolUse nudge already configured - skipping"
  else
    jq --arg cmd "$NUDGE_CMD" '
      .hooks.PreToolUse = [
        .hooks.PreToolUse[]? |
        .hooks = [
          .hooks[]? |
          if ((.command // "") | contains("vault-first-nudge"))
          then .command = $cmd else . end
        ]
      ]
    ' "$SETTINGS" > "$SETTINGS.tmp" && mv "$SETTINGS.tmp" "$SETTINGS"
    green "   PreToolUse nudge path refreshed"
  fi
else
  jq --arg cmd "$NUDGE_CMD" '
    .hooks = (.hooks // {}) |
    .hooks.PreToolUse = (.hooks.PreToolUse // []) + [{
      "matcher": "Grep|Glob|Bash",
      "hooks": [{
        "type": "command",
        "command": $cmd,
        "timeout": 5
      }]
    }]
  ' "$SETTINGS" > "$SETTINGS.tmp" && mv "$SETTINGS.tmp" "$SETTINGS"
  green "   PreToolUse nudge wired (vault-first search and shell-write reminders; off: OSB_VAULT_NUDGE=0)"
fi

# ── register slash commands ──────────────────────────────────────────────────

step "3. Registering slash commands in $CLAUDE_CONFIG/commands/..."

COMMANDS_SRC="$SKILL_DIR/commands"
COMMANDS_DST="$CLAUDE_CONFIG/commands"

if [[ ! -d "$COMMANDS_SRC" ]]; then
  yellow "   No commands/ directory in skill - skipping"
else
  mkdir -p "$COMMANDS_DST"
  linked=0
  skipped=0
  blocked=0
  for cmd in "$COMMANDS_SRC"/*.md; do
    [[ -e "$cmd" ]] || continue
    name=$(basename "$cmd")
    target="$COMMANDS_DST/$name"
    if [[ -L "$target" ]]; then
      # already a symlink - refresh it (idempotent, handles repo path changes)
      ln -snf "$cmd" "$target"
      skipped=$((skipped + 1))
    elif [[ -e "$target" ]]; then
      yellow "   Skipped $name - file already exists (not a symlink). Remove it manually if you want the skill version."
      blocked=$((blocked + 1))
    else
      ln -s "$cmd" "$target"
      linked=$((linked + 1))
    fi
  done
  green "   $linked new, $skipped refreshed, $blocked blocked"
fi

# ── optional: MCP server (Claude Code only) ───────────────────────────────────

step "4. MCP server (optional)..."
echo "   This repo ships its own MCP server (integrations/obsidian-mcp-server/)."
echo "   It is optional: in Claude Code, Claude reads/writes vault files directly"
echo "   and everything works without it. The server is mainly useful for other"
echo "   MCP clients (Claude Desktop, Cursor, Hermes). It needs 'uv' on PATH."
echo ""
MCP_CMD="claude mcp add obsidian-second-brain -s user -e OBSIDIAN_VAULT_PATH=\"$VAULT\" -- uv run --no-project --with 'mcp>=2.3,<3' python \"$SKILL_DIR/integrations/obsidian-mcp-server/server.py\""
REPLY=n
if [[ -t 0 ]]; then
  read -r -p "   Configure the bundled MCP server? [y/N] " REPLY
fi
if [[ "$REPLY" =~ ^[Yy]$ ]]; then
  if command -v claude &>/dev/null && command -v uv &>/dev/null; then
    claude mcp add obsidian-second-brain -s user -e OBSIDIAN_VAULT_PATH="$VAULT" -- uv run --no-project --with 'mcp>=2.3,<3' python "$SKILL_DIR/integrations/obsidian-mcp-server/server.py"
    green "   MCP server configured"
  else
    yellow "   claude and/or uv CLI not found - skipping MCP setup"
    echo "   Run manually when ready:"
    echo "   $MCP_CMD"
  fi
else
  echo "   Skipped. Run later if you want it:"
  echo "   $MCP_CMD"
fi

# ── done ─────────────────────────────────────────────────────────────────────

echo ""
echo "==========================="
green "Setup complete."
echo ""
echo "Next step: drop a _CLAUDE.md into your vault so Claude knows how it's structured."
echo "Open Claude Code in your vault directory and run:"
echo ""
echo "   /obsidian-init"
echo ""
echo "That's it. Claude will scan your vault and generate its operating manual."
echo ""
echo "Background agent logs: \$TMPDIR/obsidian-bg-agent-\$(id -u).log"
echo "Health check:          python scripts/vault_health.py --path \"$VAULT\""
echo ""
