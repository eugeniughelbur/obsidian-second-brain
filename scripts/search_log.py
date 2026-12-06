# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""Opt-in local log of vault searches, so real queries can become test cases.

Off unless OSB_SEARCH_LOG=1 (environment or toolkit config). When off this module touches no file. When on, each search appends one
JSON line: ts, source, query, optional mode, result_count, and up to five
result paths. Never note content, titles or snippets.

The file lives outside the vault, so it is never synced or indexed:
$XDG_STATE_HOME/obsidian-second-brain/search-log.jsonl (default
~/.local/state/...), or %LOCALAPPDATA%\\obsidian-second-brain on Windows.

Logging must never break or slow a search: every error is swallowed.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import osb_env  # noqa: E402

MAX_BYTES = 5 * 1024 * 1024
TOP_N = 5


def enabled() -> bool:
    return osb_env.env_value("OSB_SEARCH_LOG") == "1"


def log_path() -> Path:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA", "").strip() or str(
            Path.home() / "AppData" / "Local"
        )
        return Path(base) / "obsidian-second-brain" / "search-log.jsonl"
    state = os.environ.get("XDG_STATE_HOME", "").strip() or str(
        Path.home() / ".local" / "state"
    )
    return Path(state) / "obsidian-second-brain" / "search-log.jsonl"


def _trim(path: Path) -> None:
    """Past MAX_BYTES, keep the newest half, starting on a whole line."""
    if path.stat().st_size <= MAX_BYTES:
        return
    data = path.read_bytes()
    tail = data[len(data) // 2 :]
    cut = tail.find(b"\n")
    tail = tail[cut + 1 :] if cut != -1 else b""
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(tail)
    tmp.replace(path)


def log_search(
    source: str, query: str, results: Iterable[Any], mode: str | None = None
) -> None:
    """Record one search. Safe to call unconditionally."""
    try:
        if not enabled():
            return
        paths = [
            str(r["path"]).replace("\\", "/")
            for r in results
            if isinstance(r, dict) and r.get("path")
        ]
        entry: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "source": source,
            "query": query,
        }
        if mode:
            entry["mode"] = mode
        entry["result_count"] = len(paths)
        entry["top"] = paths[:TOP_N]
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=True) + "\n")
        _trim(path)
    except Exception:  # noqa: BLE001 - logging must never break a search
        return
