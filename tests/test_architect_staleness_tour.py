"""Staleness report and reading order for /obsidian-architect.

All repos and vaults are synthetic and built inside tmp_path.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import architect_scan  # noqa: E402
import architect_staleness  # noqa: E402

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git not on PATH")


def _git(repo: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@example.com", "-c", "user.name=T",
         "-c", "commit.gpgsign=false", *args],
        check=True, capture_output=True, text=True,
    )
    return out.stdout.strip()


def _write(path: Path, text: str = "x = 1\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _commit(repo: Path, msg: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", msg)
    return _git(repo, "rev-parse", "--short", "HEAD")


@pytest.fixture
def code_repo(tmp_path):
    repo = tmp_path / "tide"
    repo.mkdir()
    _git(repo, "init", "-q")
    _write(repo / "src" / "billing" / "charge.py")
    _write(repo / "src" / "ledger" / "book.py")
    return repo


def _vault(tmp_path: Path, repo: Path | None, commit: str, with_path: bool = True) -> Path:
    vault = tmp_path / "vault"
    arch = vault / "Projects" / "Tide" / "Architecture"
    arch.mkdir(parents=True)
    cp = f'codebase-path: "{repo.as_posix()}"\n' if (repo and with_path) else ""
    (arch / "Architecture - Overview.md").write_text(
        f'---\ntype: architecture-overview\nproject: "[[Tide]]"\n'
        f'scanned-commit: "{commit}"\n{cp}ai-first: true\n---\n\n# Overview\n',
        encoding="utf-8")
    for name in ("billing", "ledger"):
        (arch / f"Architecture - {name}.md").write_text(
            f'---\ntype: architecture-module\nproject: "[[Tide]]"\nmodule: "{name}"\n'
            f'path: "src/{name}"\nscanned-commit: "{commit}"\nai-first: true\n---\n\n# {name}\n',
            encoding="utf-8")
    return vault


def _report(vault: Path, repo: Path | None = None) -> dict:
    return architect_staleness.build_report(vault, repo)["overviews"][0]


@needs_git
def test_no_changes_is_current(tmp_path, code_repo):
    commit = _commit(code_repo, "init")
    ov = _report(_vault(tmp_path, code_repo, commit))
    assert ov["status"] == "ok"
    assert ov["stale"] is False
    assert ov["commits_since"] == 0
    assert ov["stale_modules"] == []
    assert sorted(ov["fresh_modules"]) == ["billing", "ledger"]


@needs_git
def test_change_under_one_module(tmp_path, code_repo):
    commit = _commit(code_repo, "init")
    _write(code_repo / "src" / "billing" / "refund.py")
    _write(code_repo / "README.txt", "hi\n")
    _commit(code_repo, "add refund")
    ov = _report(_vault(tmp_path, code_repo, commit))
    assert ov["stale"] is True
    assert ov["commits_since"] == 1
    assert [m["module"] for m in ov["stale_modules"]] == ["billing"]
    assert ov["stale_modules"][0]["changed_files"] == ["src/billing/refund.py"]
    assert ov["fresh_modules"] == ["ledger"]
    assert ov["unmapped_changed_files"] == ["README.txt"]


@needs_git
def test_new_and_vanished_module(tmp_path, code_repo):
    commit = _commit(code_repo, "init")
    _write(code_repo / "src" / "audit" / "log.py")
    shutil.rmtree(code_repo / "src" / "ledger")
    _commit(code_repo, "reshape")
    ov = _report(_vault(tmp_path, code_repo, commit))
    assert ov["new_modules"] == ["src/audit"]
    assert ov["vanished_modules"] == ["src/ledger"]
    assert ov["stale"] is True


@needs_git
def test_unknown_commit_reports_status(tmp_path, code_repo):
    _commit(code_repo, "init")
    ov = _report(_vault(tmp_path, code_repo, "deadbee"))
    assert ov["status"] == "unknown-commit"
    assert ov["stale"] is False


def test_missing_repo_reports_status(tmp_path):
    gone = tmp_path / "nowhere"
    ov = _report(_vault(tmp_path, gone, "abc1234"))
    assert ov["status"] == "missing-repo"


@needs_git
def test_repo_flag_is_fallback_when_path_not_recorded(tmp_path, code_repo):
    commit = _commit(code_repo, "init")
    vault = _vault(tmp_path, code_repo, commit, with_path=False)
    assert _report(vault)["status"] == "no-repo-path"
    assert _report(vault, code_repo)["status"] == "ok"


@needs_git
def test_cli_json_and_text_exit_zero(tmp_path, code_repo):
    commit = _commit(code_repo, "init")
    vault = _vault(tmp_path, code_repo, commit)
    script = str(REPO_ROOT / "scripts" / "architect_staleness.py")
    res = subprocess.run([sys.executable, script, "--vault", str(vault), "--json"],
                         check=False, capture_output=True, text=True)
    assert res.returncode == 0
    assert json.loads(res.stdout)["overviews"][0]["status"] == "ok"
    res = subprocess.run([sys.executable, script, "--vault", str(vault)],
                         check=False, capture_output=True, text=True)
    assert res.returncode == 0
    assert "current" in res.stdout


def test_cli_bad_vault_exits_two(tmp_path):
    script = str(REPO_ROOT / "scripts" / "architect_staleness.py")
    res = subprocess.run([sys.executable, script, "--vault", str(tmp_path / "nope")],
                         check=False, capture_output=True, text=True)
    assert res.returncode == 2


def _fake_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "fake"
    _write(repo / "src" / "cli" / "main.py", "from core import run\n")
    _write(repo / "src" / "core" / "engine.py", "def run():\n    pass\n")
    _write(repo / "src" / "api" / "routes.py", "import core\n")
    _write(repo / "src" / "jobs" / "task.py", "from core.engine import run\n")
    _write(repo / "src" / "leaf" / "util.py", "x = 1\n")
    _write(repo / "src" / "tests" / "test_x.py", "import core\n")
    return repo


def test_reading_order_entry_core_leaf_support(tmp_path):
    data = architect_scan.scan(_fake_repo(tmp_path), 12)
    order = data["reading_order"]
    assert [m["name"] for m in order] == ["cli", "core", "api", "jobs", "leaf", "tests"]
    by = {m["name"]: m for m in order}
    assert by["cli"]["reason"] == "entry point"
    assert by["core"]["reason"] == "core, used by 4 modules"
    assert by["leaf"]["reason"] == "core, not used by other modules"
    assert by["tests"]["reason"] == "support"


def test_reading_order_ties_broken_by_path_and_deterministic(tmp_path):
    repo = _fake_repo(tmp_path)
    first = architect_scan.reading_order(repo, architect_scan.propose_modules(repo, 12))
    architect_scan._FILE_CACHE.clear()
    second = architect_scan.reading_order(repo, list(reversed(architect_scan.propose_modules(repo, 12))))
    assert first == second
    tied = [m["path"] for m in first if m["reason"] == "core, not used by other modules"]
    assert tied == sorted(tied)
