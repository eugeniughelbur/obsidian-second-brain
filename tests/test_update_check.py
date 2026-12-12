"""The session-start update notice: cache only in the hook, refresh in the background."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import update_check  # noqa: E402  (import after sys.path shim, matching sibling tests)


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A fake skill root at v0.21.0, an isolated cache, the check switched on."""
    root = tmp_path / "skill"
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text('{"version": "0.21.0"}', encoding="utf-8")
    monkeypatch.setenv("OSB_UPDATE_CHECK", "1")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "cache"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("OBSIDIAN_ENV_FILE", str(tmp_path / "none.env"))
    monkeypatch.delenv("CLAUDE_PLUGIN_ROOT", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_ENTRYPOINT", raising=False)
    monkeypatch.delenv("OBSIDIAN_IDLE_SAVE_CHILD", raising=False)
    spawned = []
    monkeypatch.setattr(update_check, "spawn_refresh", lambda: spawned.append(1))
    return root, spawned


def write_cache(tag, age=0):
    path = update_check.cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"checked_at": time.time() - age, "latest_tag": tag}))


def test_newer_tag_shows_clone_command(env):
    root, _ = env
    write_cache("v0.22.0")
    line = update_check.notice(root)
    assert "v0.22.0 is out (you have v0.21.0)" in line
    assert f'bash "{root / "update.sh"}"' in line
    assert "once" in line


def test_newer_tag_shows_plugin_command(env, monkeypatch):
    root, _ = env
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(root))
    write_cache("0.22.0")
    assert "/plugin update obsidian-second-brain" in update_check.notice(root)


def test_plugin_command_under_claude_config_dir(env, tmp_path, monkeypatch):
    config = tmp_path / "claude-config"
    cached = config / "plugins" / "cache" / "osb"
    cached.mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    assert update_check.update_command(cached) == "/plugin update obsidian-second-brain"


@pytest.mark.parametrize("tag", ["v0.21.0", "v0.20.9", "v0.22.0-rc1", "garbage", "", None, 7])
def test_no_notice_for_same_older_prerelease_or_garbage(env, tag):
    root, _ = env
    write_cache(tag)
    assert update_check.notice(root) == ""


def test_stale_cache_spawns_refresh_fresh_does_not(env):
    root, spawned = env
    write_cache("v0.21.0", age=25 * 3600)
    update_check.notice(root)
    assert spawned == [1]
    spawned.clear()
    write_cache("v0.21.0", age=60)
    update_check.notice(root)
    assert spawned == []


def test_missing_cache_spawns_refresh_and_shows_nothing(env):
    root, spawned = env
    assert update_check.notice(root) == ""
    assert spawned == [1]


def test_refresh_reads_local_file_url(env, tmp_path, monkeypatch):
    feed = tmp_path / "latest.json"
    feed.write_text(json.dumps({"tag_name": "v0.30.0"}))
    monkeypatch.setenv("OSB_UPDATE_CHECK_URL", feed.as_uri())
    update_check.refresh()
    assert update_check.read_cache()["latest_tag"] == "v0.30.0"


def test_failure_is_silent_and_bumps_checked_at(env, tmp_path, monkeypatch):
    root, _ = env
    write_cache("v0.22.0", age=48 * 3600)
    before = update_check.read_cache()["checked_at"]
    monkeypatch.setenv("OSB_UPDATE_CHECK_URL", (tmp_path / "missing.json").as_uri())
    update_check.refresh()
    cache = update_check.read_cache()
    assert cache["latest_tag"] == "v0.22.0"
    assert cache["checked_at"] > before + 24 * 3600
    assert "v0.22.0 is out" in update_check.notice(root)


def test_off_switch_means_no_refresh_and_no_line(env, monkeypatch):
    root, spawned = env
    write_cache("v0.22.0", age=48 * 3600)
    monkeypatch.setenv("OSB_UPDATE_CHECK", "0")
    assert update_check.notice(root) == ""
    assert spawned == []


def test_off_switch_in_config_file(env, tmp_path, monkeypatch):
    root, spawned = env
    cfg = tmp_path / "osb.env"
    cfg.write_text("OSB_UPDATE_CHECK=0\n")
    monkeypatch.delenv("OSB_UPDATE_CHECK")
    monkeypatch.setenv("OBSIDIAN_ENV_FILE", str(cfg))
    assert update_check.notice(root) == ""
    assert spawned == []


def test_headless_run_is_skipped(env, monkeypatch):
    root, spawned = env
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "sdk-cli")
    assert update_check.notice(root) == ""
    assert spawned == []


def test_local_version_falls_back_to_pyproject(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nversion = "1.2.3"\n')
    assert update_check.local_version(tmp_path) == (1, 2, 3)


def run_hook(tmp_path, **extra):
    import os
    envv = dict(os.environ, **extra)
    return subprocess.run(
        [sys.executable, "hooks/load_vault_context.py"], cwd=REPO_ROOT, input="{}",
        env=envv, check=False, capture_output=True, text=True, encoding="utf-8",
    )


def test_hook_adds_one_line_when_newer_and_nothing_when_off(env, tmp_path):
    cache = tmp_path / "cache" / "obsidian-second-brain"
    cache.mkdir(parents=True)
    (cache / "update-check.json").write_text(
        json.dumps({"checked_at": time.time(), "latest_tag": "v99.0.0"}))
    common = dict(XDG_CACHE_HOME=str(tmp_path / "cache"), LOCALAPPDATA=str(tmp_path / "cache"),
                  OBSIDIAN_VAULT_PATH="", OBSIDIAN_ENV_FILE=str(tmp_path / "none.env"))
    on = run_hook(tmp_path, OSB_UPDATE_CHECK="1", **common)
    off = run_hook(tmp_path, OSB_UPDATE_CHECK="0", **common)
    on_ctx = json.loads(on.stdout)["hookSpecificOutput"]["additionalContext"]
    off_ctx = json.loads(off.stdout)["hookSpecificOutput"]["additionalContext"]
    assert "v99.0.0 is out" in on_ctx
    assert "is out" not in off_ctx
    assert on_ctx.startswith(off_ctx.rstrip("\n"))
