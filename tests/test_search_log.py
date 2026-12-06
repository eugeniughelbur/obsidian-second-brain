"""Opt-in search log: off by default, no content, capped, never breaks a search."""

import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "integrations" / "obsidian-mcp-server"))

import search_log  # noqa: E402
import vault_search  # noqa: E402
from _mcp_harness import load_server  # noqa: E402

SECRET = "zebrafinch-secret-body-text"


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    vault = tmp_path / "vault"
    vault.mkdir()
    for i in range(8):
        (vault / f"Orchid {i}.md").write_text(
            f"# Orchid {i}\norchid status {SECRET}\n", encoding="utf-8"
        )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "state"))
    monkeypatch.setenv("OBSIDIAN_ENV_FILE", str(home / "missing.env"))
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(vault))
    monkeypatch.setenv("OBSIDIAN_SEARCH_SEMANTIC", "0")
    monkeypatch.delenv("OSB_SEARCH_LOG", raising=False)
    return tmp_path


def entries():
    p = search_log.log_path()
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()]


def test_off_by_default_writes_nothing(env):
    vault_search.main(["orchid", "--lexical"])
    assert not search_log.log_path().parent.exists()


def test_other_values_do_not_enable(env, monkeypatch):
    monkeypatch.setenv("OSB_SEARCH_LOG", "true")
    vault_search.main(["orchid", "--lexical"])
    assert not search_log.log_path().exists()


def test_cli_search_is_logged_without_content(env, monkeypatch, capsys):
    monkeypatch.setenv("OSB_SEARCH_LOG", "1")
    vault_search.main(["orchid status", "--lexical", "--limit", "20"])
    (e,) = entries()
    assert e["source"] == "cli"
    assert e["query"] == "orchid status"
    assert e["mode"] == "lexical"
    assert e["result_count"] == 8
    assert e["ts"].endswith("+00:00")
    assert set(e) == {"ts", "source", "query", "mode", "result_count", "top"}
    raw = search_log.log_path().read_text(encoding="utf-8")
    assert SECRET not in raw
    assert "snippet" not in raw


def test_top_is_capped_at_five(env, monkeypatch):
    monkeypatch.setenv("OSB_SEARCH_LOG", "1")
    vault_search.main(["orchid", "--lexical", "--limit", "20"])
    (e,) = entries()
    assert e["result_count"] == 8
    assert len(e["top"]) == 5
    assert all("\\" not in p for p in e["top"])


def test_mcp_search_is_logged(env, monkeypatch):
    monkeypatch.setenv("OSB_SEARCH_LOG", "1")
    server = load_server()
    out = json.loads(server.obsidian_search("orchid status", limit=3))
    assert len(out["results"]) == 3
    (e,) = entries()
    assert e["source"] == "mcp"
    assert "mode" not in e
    assert e["result_count"] == 3
    assert SECRET not in search_log.log_path().read_text(encoding="utf-8")


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_file_mode_is_0600(env, monkeypatch):
    monkeypatch.setenv("OSB_SEARCH_LOG", "1")
    vault_search.main(["orchid", "--lexical"])
    assert search_log.log_path().stat().st_mode & 0o777 == 0o600


def test_cap_keeps_newest_half(env, monkeypatch):
    monkeypatch.setenv("OSB_SEARCH_LOG", "1")
    monkeypatch.setattr(search_log, "MAX_BYTES", 2000)
    for i in range(60):
        search_log.log_search("cli", f"query number {i:03d}", [{"path": "a.md"}])
    p = search_log.log_path()
    assert p.stat().st_size <= 2000 + 400
    got = entries()
    assert got[-1]["query"] == "query number 059"
    assert 10 < len(got) < 40
    nums = [int(x["query"][-3:]) for x in got]
    assert nums == sorted(nums)


def test_broken_log_path_never_breaks_search(env, monkeypatch, capsys):
    monkeypatch.setenv("OSB_SEARCH_LOG", "1")
    blocker = env / "blocker"
    blocker.write_text("a file, not a directory", encoding="utf-8")
    monkeypatch.setenv("XDG_STATE_HOME", str(blocker))
    monkeypatch.setenv("LOCALAPPDATA", str(blocker))
    assert vault_search.main(["orchid", "--lexical"]) == 0
    assert json.loads(capsys.readouterr().out)
    server = load_server()
    assert json.loads(server.obsidian_search("orchid"))["results"]
