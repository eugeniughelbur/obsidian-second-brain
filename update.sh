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
# No folder: installed before install.sh followed CLAUDE_CONFIG_DIR. The skill link and
# hooks are missing there too, so copying commands alone would leave half an install.
if [ ! -d "$COMMANDS_DIR" ]; then
  echo "  $COMMANDS_DIR does not exist - run this to install there:"
  echo "    bash \"$SKILL_DIR/install.sh\""
fi
for file in "$SKILL_DIR/commands/"*.md; do
  name=$(basename "$file")
  dest="$COMMANDS_DIR/$name"
  [ -d "$COMMANDS_DIR" ] || break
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
