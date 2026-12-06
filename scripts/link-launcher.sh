#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
# =============================================================================
# link-launcher.sh - put the `osb` command on the user's PATH
# =============================================================================
# `source` this file after scripts/platform-home.sh, then call
#   osb_link_launcher <skill_dir>
# It links <skill_dir>/bin/osb to ~/.local/bin/osb (home per osb_platform_home).
# Never replaces a file or link that is not ours, never edits shell rc files.
# Used by install.sh and update.sh. Bash 3.2 compatible.
# =============================================================================

# A link is ours when it points at a bin/osb file that is the launcher (or at a
# bin/osb that no longer exists, such as a moved clone).
_osb_link_is_ours() {
  local link="$1" target
  [ -L "$link" ] || return 1
  target="$(readlink "$link")"
  case "$target" in */bin/osb) ;; *) return 1 ;; esac
  [ -e "$link" ] || return 0
  grep -q "obsidian-second-brain launcher" "$link" 2>/dev/null
}

osb_link_launcher() {
  local skill_dir="$1" src dest_dir dest
  src="$skill_dir/bin/osb"
  dest_dir="$OSB_HOME/.local/bin"
  dest="$dest_dir/osb"
  [ -f "$src" ] || return 0
  chmod +x "$src" 2>/dev/null || true

  if [ -e "$dest" ] || [ -L "$dest" ]; then
    if _osb_link_is_ours "$dest"; then
      if [ "$(readlink "$dest")" = "$src" ]; then
        echo "osb command already linked at $dest"
        _osb_path_hint "$dest_dir"
        return 0
      fi
      rm -f "$dest"
    else
      echo "Skipping the osb command: $dest already exists and is not ours."
      return 0
    fi
  fi

  mkdir -p "$dest_dir"
  if [ "${OSB_WIN:-0}" = 1 ]; then
    if MSYS=winsymlinks:nativestrict ln -s "$src" "$dest" 2>/dev/null; then
      echo "osb command linked at $dest"
    else
      echo "Skipping the osb command: symlinks need Developer Mode on Windows. Run it with: bash \"$src\""
      return 0
    fi
  else
    ln -s "$src" "$dest"
    echo "osb command linked at $dest"
  fi
  _osb_path_hint "$dest_dir"
}

_osb_path_hint() {
  case ":$PATH:" in
    *":$1:"*) ;;
    *) echo "  $1 is not on your PATH. Add this to your shell profile: export PATH=\"$1:\$PATH\"" ;;
  esac
}
