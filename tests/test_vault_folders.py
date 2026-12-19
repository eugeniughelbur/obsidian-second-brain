"""`Logs/` and `Research/` may be spelled in lowercase, like every other wiki-style folder."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest
from _bash import BASH

REPO_ROOT = Path(__file__).resolve().parents[1]
for sub in ("scripts", "hooks", "integrations/obsidian-mcp-server"):
    sys.path.insert(0, str(REPO_ROOT / sub))

import ingest_batch  # noqa: E402
import vault_first_nudge  # noqa: E402
import vault_ops  # noqa: E402
from vault_folders import root_folder  # noqa: E402

MAP = "## Folder Map\n\n| Type | Folder |\n|---|---|\n| Dev log | `wiki/logs/` |\n"


def dirs(root: Path) -> set[str]:
    return {p.name for p in root.iterdir() if p.is_dir()}


def test_default_without_a_folder_or_a_map(tmp_path):
    assert root_folder(tmp_path, "Logs") == "Logs"
    assert root_folder(tmp_path / "missing", "Logs") == "Logs"


@pytest.mark.parametrize("name", ["Logs", "logs"])
def test_the_spelling_on_disk_wins(tmp_path, name):
    (tmp_path / name).mkdir()
    other = "logs" if name == "Logs" else "Logs"
    (tmp_path / "_CLAUDE.md").write_text(MAP + f"| Log | `{other}/` |\n", encoding="utf-8")
    assert root_folder(tmp_path, "Logs") == name


def test_the_folder_map_names_a_folder_that_does_not_exist_yet(tmp_path):
    (tmp_path / "_CLAUDE.md").write_text(
        MAP + "| Research | `research/<subfolder>/` |\n\nProse about `logs/`.\n", encoding="utf-8")
    assert root_folder(tmp_path, "Research") == "research"
    # Neither the wiki/logs/ row nor prose outside the table names the operation log.
    assert root_folder(tmp_path, "Logs") == "Logs"


def test_a_file_is_not_the_folder(tmp_path):
    (tmp_path / "logs").write_text("", encoding="utf-8")
    assert root_folder(tmp_path, "Logs") == "Logs"


def test_both_spellings_on_disk(tmp_path):
    (tmp_path / "Logs").mkdir()
    try:
        (tmp_path / "logs").mkdir()
    except FileExistsError:
        pytest.skip("case-insensitive filesystem")
    assert root_folder(tmp_path, "Logs") == "Logs"
    (tmp_path / "_CLAUDE.md").write_text("| Log | `logs/` |\n", encoding="utf-8")
    assert root_folder(tmp_path, "Logs") == "logs"


def test_mcp_log_line_reports_the_real_path(tmp_path):
    (tmp_path / "logs").mkdir()
    rel = vault_ops._append_log_line(tmp_path, "save", "x")
    assert rel == f"logs/{date.today().isoformat()}.md"
    assert (tmp_path / rel).is_file()
    assert dirs(tmp_path) == {"logs"} and not (tmp_path / "log.md").exists()


def test_research_notes_and_log_use_the_lowercase_folders(tmp_path, monkeypatch):
    from research.lib import vault

    (tmp_path / "logs").mkdir()
    (tmp_path / "research").mkdir()
    monkeypatch.setattr(vault, "VAULT_PATH", tmp_path)
    note = vault.write_note("research", "topic", {"type": "research"}, "body")
    assert note.relative_to(tmp_path).parts[:2] == ("research", "Web")
    assert vault.append_to_log("research on topic") is True
    assert list((tmp_path / "logs").glob("*.md"))
    assert dirs(tmp_path) == {"logs", "research"} and not (tmp_path / "log.md").exists()


def test_ingest_receipts_round_trip_in_lowercase_logs(tmp_path):
    vault = tmp_path.resolve()
    for name in ("logs", "raw", "sources"):
        (vault / name).mkdir()
    source = vault / "sources" / "a.md"
    source.write_text("text", encoding="utf-8")
    (vault / "raw" / "a.md").write_text("---\ntype: source\n---\n\ntext\n", encoding="utf-8")
    ingest_batch.complete(vault, {
        "source_path": "sources/a.md", "source_file_hash": ingest_batch.digest(source),
        "raw_path": "raw/a.md"})
    assert list((vault / "logs").glob("*.md")) and not (vault / "log.md").exists()
    assert ingest_batch.receipts(vault)


@pytest.mark.parametrize("rel,checked", [
    ("logs/2026-12-19.md", False), ("Logs/2026-12-19.md", False),
    ("wiki/logs/2026-12-19 - Work.md", True),
])
def test_hooks_skip_the_operation_log_but_not_dev_logs(tmp_path, rel, checked):
    if os.name == "nt" and checked:
        pytest.skip("Windows matches */Logs/* in any case, so wiki/logs/ was never checked there")
    note = tmp_path / rel
    note.parent.mkdir(parents=True)
    note.write_text("no frontmatter\n", encoding="utf-8")
    result = subprocess.run(
        [BASH, str(REPO_ROOT / "hooks" / "validate-ai-first.sh")],
        input=json.dumps({"tool_name": "Write", "tool_input": {"file_path": str(note)}}),
        env=dict(os.environ, OBSIDIAN_VAULT_PATH=str(tmp_path)), capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert bool(result.stdout.strip()) is checked
    assert vault_first_nudge._is_checked_note(str(note), str(tmp_path)) is checked
