# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""Session-start "a new version is out" notice.

The SessionStart hook calls `notice()`. It only reads a small cache file, so it
adds no latency. When the cache is missing or older than 24 hours it starts a
detached background process (`python update_check.py --refresh`) that asks the
GitHub releases API for the latest tag and rewrites the cache. The notice shows
from the next session.

Sent to GitHub: one anonymous GET with a generic User-Agent. Nothing else.
Off switch: OSB_UPDATE_CHECK=0 (environment or the toolkit config file). Off
means no network call and no notice.

Test hooks: OSB_UPDATE_CHECK_URL replaces the API URL (file:// or a local
server), OSB_UPDATE_CHECK_SYNC=1 runs the refresh inline instead of spawning.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import osb_env  # noqa: E402  (depends on the sys.path insert above)

API_URL = "https://api.github.com/repos/eugeniughelbur/obsidian-second-brain/releases/latest"
USER_AGENT = "obsidian-second-brain-update-check"
MAX_AGE = 24 * 60 * 60
TIMEOUT = 3
_SEMVER = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")


def cache_path() -> Path:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    else:
        base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "obsidian-second-brain" / "update-check.json"


def parse_version(text: object) -> tuple[int, int, int] | None:
    """A plain release version as a tuple. Pre-releases and junk give None."""
    m = _SEMVER.match(str(text or "").strip())
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def local_version(root: Path) -> tuple[int, int, int] | None:
    try:
        data = json.loads((root / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        found = parse_version(data.get("version"))
        if found:
            return found
    except (OSError, ValueError, AttributeError):
        pass
    try:
        text = (root / "pyproject.toml").read_text(encoding="utf-8")
    except OSError:
        return None
    m = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
    return parse_version(m.group(1)) if m else None


def enabled() -> bool:
    if osb_env.env_value("OSB_UPDATE_CHECK").lower() in ("0", "false", "off", "no"):
        return False
    if os.environ.get("OBSIDIAN_IDLE_SAVE_CHILD"):
        return False
    return not os.environ.get("CLAUDE_CODE_ENTRYPOINT", "").startswith("sdk-")


def read_cache() -> dict:
    try:
        data = json.loads(cache_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def refresh() -> None:
    """Fetch the latest tag and rewrite the cache. Silent on any failure."""
    cache = read_cache()
    latest = cache.get("latest_tag", "")
    try:
        req = urllib.request.Request(
            os.environ.get("OSB_UPDATE_CHECK_URL") or API_URL,
            headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"},
        )
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:  # noqa: S310
            tag = json.loads(resp.read(1_000_000).decode("utf-8")).get("tag_name")
        if isinstance(tag, str):
            latest = tag
    except Exception:  # noqa: BLE001 - a failed check is never worth a message
        pass
    path = cache_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"checked_at": time.time(), "latest_tag": latest}),
                       encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def spawn_refresh() -> None:
    if os.environ.get("OSB_UPDATE_CHECK_SYNC") == "1":
        refresh()
        return
    kwargs: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
                    "stderr": subprocess.DEVNULL}
    if os.name == "nt":
        kwargs["creationflags"] = (getattr(subprocess, "DETACHED_PROCESS", 0x8)
                                   | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200))
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--refresh"], **kwargs)


def update_command(root: Path) -> str:
    plugin_dirs = [Path.home() / ".claude" / "plugins"]
    config_dir = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
    if config_dir:
        plugin_dirs.append(Path(config_dir).expanduser() / "plugins")
    try:
        parents = root.resolve().parents
        under_plugins = any(d.resolve() in parents for d in plugin_dirs)
    except OSError:
        under_plugins = False
    if os.environ.get("CLAUDE_PLUGIN_ROOT") or under_plugins:
        return "/plugin update obsidian-second-brain"
    return f'bash "{root / "update.sh"}"'


def notice(root: Path) -> str:
    """The one-line notice, or "". Never raises, never blocks."""
    try:
        if not enabled():
            return ""
        cache = read_cache()
        checked = cache.get("checked_at")
        if not isinstance(checked, (int, float)) or time.time() - checked > MAX_AGE:
            spawn_refresh()
            cache = read_cache()
        latest = parse_version(cache.get("latest_tag"))
        local = local_version(root)
        if not latest or not local or latest <= local:
            return ""
        have = "v%d.%d.%d" % local
        out = "v%d.%d.%d" % latest
        return (
            f"obsidian-second-brain {out} is out (you have {have}). "
            f"Update with: {update_command(root)}\n"
            "Mention this to the user once in your first reply, then drop it.\n"
        )
    except Exception:  # noqa: BLE001 - never fail the hook over an update notice
        return ""


if __name__ == "__main__":
    if "--refresh" in sys.argv:
        refresh()
