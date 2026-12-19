# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""How a vault spells the two root folders the scripts write to by name.

`Logs/` and `Research/` are the only capitalized folders in a wiki-style vault, so
some vaults keep them as `logs/` and `research/`. A script that writes to the fixed
name finds such a folder on macOS and Windows, but reports a path that is not the
one on disk, and on a case-sensitive filesystem it misses the folder: the log entry
goes to `log.md` and the research note to a second `Research/`.

Stdlib-only: the MCP server runs without the research toolkit's dependencies.
"""

from __future__ import annotations

import re
from pathlib import Path


def root_folder(vault: Path, default: str) -> str:
    """`default` as this vault spells it. Only the case may differ.

    The folder on disk wins. With both spellings on disk, or neither, the vault's
    `_CLAUDE.md` Folder Map decides (a table row naming `research/` in backticks),
    else `default`.
    """
    try:
        found = sorted(p.name for p in vault.iterdir()
                       if p.name.lower() == default.lower() and p.is_dir())
    except OSError:
        found = []
    if len(found) == 1:
        return found[0]
    mapped = _mapped_name(vault, default)
    if mapped and (not found or mapped in found):
        return mapped
    return default if not found or default in found else found[0]


def _mapped_name(vault: Path, default: str) -> str | None:
    try:
        manual = (vault / "_CLAUDE.md").read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return None
    # The backtick right before the name keeps `wiki/logs/` (dev logs) out.
    cell = re.compile(rf"`({re.escape(default)})/", re.IGNORECASE)
    for line in manual.splitlines():
        if line.lstrip().startswith("|") and (m := cell.search(line)):
            return m.group(1)
    return None
