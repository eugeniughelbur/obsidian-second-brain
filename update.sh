#!/bin/bash
# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur

set -e

SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Home for config and Claude Code state (OSB_HOME, OSB_WIN): USERPROFILE on
# Windows shells, HOME elsewhere. See scripts/platform-home.sh.
. "$SKILL_DIR/scripts/platform-home.sh"
osb_platform_home
. "$SKILL_DIR/scripts/link-launcher.sh"
# $CLAUDE_CONFIG_DIR when set, else ~/.claude, where install.sh puts the commands.
osb_claude_dir
COMMANDS_DIR="$OSB_CLAUDE_DIR/commands"

# Pull latest
if [ -d "$SKILL_DIR/.git" ]; then
  echo "Pulling latest changes..."
  git -C "$SKILL_DIR" pull
else
  echo "Not a git repo - skipping pull. Update the files in $SKILL_DIR manually."
fi

# Symlinked commands pick up git pull automatically.
# Copied commands (Windows without Developer Mode) need an explicit refresh.
echo "Updating slash commands..."
updated=0
# The skill is installed in this folder when its link or one of its obsidian-* commands is
# there. An install from before install.sh followed CLAUDE_CONFIG_DIR has neither, and the
# commands folder may hold only the user's own files: copying would overwrite the ones
# that share a name and leave half an install.
installed=0
[ -d "$COMMANDS_DIR" ] && [ -e "$OSB_CLAUDE_DIR/skills/obsidian-second-brain" ] && installed=1
for file in "$SKILL_DIR/commands/"obsidian-*.md; do
  dest="$COMMANDS_DIR/$(basename "$file")"
  if [ -e "$dest" ] || [ -L "$dest" ]; then installed=1; break; fi
done
if [ "$installed" -eq 0 ]; then
  echo "  The skill is not installed in $OSB_CLAUDE_DIR - run this to install it there:"
  echo "    bash \"$SKILL_DIR/install.sh\""
fi
for file in "$SKILL_DIR/commands/"*.md; do
  name=$(basename "$file")
  dest="$COMMANDS_DIR/$name"
  [ "$installed" -eq 1 ] || break
  if [ -L "$dest" ]; then
    : # symlink - already current after git pull
  else
    cp "$file" "$dest"
    echo "  updated $name"
    updated=$((updated + 1))
  fi
done
[ "$updated" -gt 0 ] && echo "  $updated command(s) refreshed (copied, not symlinked)"

# Refresh the osb terminal command link (adds it for installs that predate it).
osb_link_launcher "$SKILL_DIR"

echo ""
echo "Done. Restart Claude Code to pick up the changes."
