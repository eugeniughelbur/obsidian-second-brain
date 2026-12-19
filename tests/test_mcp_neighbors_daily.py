"""obsidian_neighbors and obsidian_daily_note on a synthetic vault.

Both tools are read-only. The clock is frozen through vault_ops._today.
"""

from __future__ import annotations

import datetime as dt
import importlib
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "integrations" / "obsidian-mcp-server"))
sys.path.insert(0, str(REPO_ROOT / "scripts"))


def _write(root: Path, rel: str, fm: str = "type: note", body: str = "body\n"):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"---\n{fm}\n---\n\n{body}", encoding="utf-8")
    return p


def _snapshot(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in root.rglob("*") if p.is_file()}


@pytest.fixture()
def vault(tmp_path, monkeypatch):
    v = tmp_path / "vault"
    v.mkdir()
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(v))
    import vault_ops

    importlib.reload(vault_ops)
    vault_ops._GRAPH_CACHE.clear()
    monkeypatch.setattr(vault_ops, "_today", lambda: dt.date(2026, 3, 10))
    return v, vault_ops


# ---------- neighbors ----------


@pytest.fixture()
def graph(vault):
    v, ops = vault
    _write(v, "wiki/Tide Gateway.md", "type: project",
           "Built by [[Ada]]. Uses [[Wave Cache|cache]] and [[Not Written Yet]].\n")
    _write(v, "wiki/Ada.md", "type: person", "Lead of [[Tide Gateway]].\n")
    _write(v, "wiki/Wave Cache.md", "type: tool", "A cache.\n")
    _write(v, "wiki/Standup.md", body="Discussed [[Tide Gateway]].\n")
    return v, ops


def test_neighbors_happy_path(graph):
    v, ops = graph
    out = ops.neighbors("Tide Gateway")
    assert out["note"] == "wiki/Tide Gateway.md"
    assert out["outgoing"] == ["wiki/Ada.md", "wiki/Wave Cache.md"]
    assert out["incoming"] == ["wiki/Ada.md", "wiki/Standup.md"]
    assert out["dangling"] == ["Not Written Yet"]
    assert out["counts"] == {"outgoing": 2, "dangling": 1, "incoming": 2, "typed": 0}
    assert out["truncated"] is False


def test_neighbors_is_read_only(graph):
    v, ops = graph
    before = _snapshot(v)
    ops.neighbors("Tide Gateway")
    ops.daily_note("today")
    assert _snapshot(v) == before


def test_neighbors_typed_relations_both_directions(vault):
    v, ops = vault
    _write(v, "wiki/Tide Gateway.md", "type: project\nrelations:\n  depends_on: [\"[[Wave Cache]]\"]",
           "Plain body.\n")
    _write(v, "wiki/Wave Cache.md", "type: tool", "A cache.\n")
    _write(v, "wiki/Ada.md", "type: person\nrelations:\n  decided_by: [\"[[Tide Gateway]]\"]", "Hi.\n")
    out = ops.neighbors("Tide Gateway")
    assert {"path": "wiki/Wave Cache.md", "type": "depends_on", "direction": "out"} in out["typed"]
    assert {"path": "wiki/Ada.md", "type": "decided_by", "direction": "in"} in out["typed"]
    assert out["counts"]["typed"] == 2


def test_neighbors_ambiguous_name_returns_candidates_only(vault):
    v, ops = vault
    _write(v, "People/Alex.md", "type: person")
    _write(v, "Clients/Alex.md", "type: client")
    out = ops.neighbors("Alex")
    assert out["ambiguous"] is True
    assert out["candidates"] == ["Clients/Alex.md", "People/Alex.md"]
    assert out["candidate_count"] == 2
    assert "outgoing" not in out and "incoming" not in out


def test_neighbors_exact_path_wins_and_shared_stem_needs_folder(vault):
    v, ops = vault
    _write(v, "People/Alex.md", "type: person")
    _write(v, "Clients/Alex.md", "type: client")
    _write(v, "Daily/bare.md", body="Met [[Alex]].\n")
    _write(v, "Daily/qualified.md", body="Met [[People/Alex]].\n")
    out = ops.neighbors("People/Alex.md")
    assert out["note"] == "People/Alex.md"
    assert out["incoming"] == ["Daily/qualified.md"]
    assert "folder" in out["note_shared_name"]
    # the graph resolves a bare [[Alex]] to Clients/Alex; the backlinks rule does not count it
    assert ops.neighbors("Clients/Alex.md")["incoming"] == []


def test_neighbors_unknown_note_and_bad_input(vault):
    v, ops = vault
    assert "not found" in ops.neighbors("Nothing Here")["error"]
    assert "required" in ops.neighbors("  ")["error"]
    assert "integer" in ops.neighbors("x", limit="5")["error"]


def test_neighbors_caps_lists_but_reports_full_totals(vault):
    v, ops = vault
    _write(v, "hub.md", body="".join(f"[[Leaf {i:02d}]] " for i in range(5)) + "\n")
    for i in range(5):
        _write(v, f"Leaf {i:02d}.md", body="[[hub]]\n")
    out = ops.neighbors("hub", limit=2)
    assert len(out["outgoing"]) == 2 and len(out["incoming"]) == 2
    assert out["counts"]["outgoing"] == 5 and out["counts"]["incoming"] == 5
    assert out["truncated"] is True and out["limit"] == 2
    assert ops.neighbors("hub", limit=9999)["limit"] == 200


def test_neighbors_skips_export_trash_and_backup_folders(vault):
    v, ops = vault
    _write(v, "Core.md", body="See [[Other]].\n")
    _write(v, "Other.md")
    _write(v, "_export/Copy.md", body="Points at [[Core]].\n")
    _write(v, ".trash/Gone.md", body="Points at [[Core]].\n")
    out = ops.neighbors("Core")
    assert out["incoming"] == []
    assert out["outgoing"] == ["Other.md"]
    assert ops.neighbors("_export/Copy.md").get("error")


# ---------- daily note ----------


def test_daily_today_yesterday_and_explicit(vault):
    v, ops = vault
    _write(v, "wiki/daily/2026-03-10.md", "type: daily", "Today body.\n")
    _write(v, "wiki/daily/2026-03-09.md", "type: daily", "Yesterday body.\n")
    _write(v, "wiki/daily/2025-12-31.md", "type: daily", "Old body.\n")
    for arg in ("", "today", " Today "):
        out = ops.daily_note(arg)
        assert out["date"] == "2026-03-10" and out["exists"] is True
        assert "Today body." in out["content"] and out["truncated"] is False
    assert "Yesterday body." in ops.daily_note("yesterday")["content"]
    explicit = ops.daily_note("2025-12-31")
    assert explicit["path"] == "wiki/daily/2025-12-31.md" and "Old body." in explicit["content"]


def test_daily_missing_returns_create_path_and_hint(vault):
    v, ops = vault
    _write(v, "wiki/daily/2026-03-09.md", "type: daily")
    before = _snapshot(v)
    out = ops.daily_note("today")
    assert out["exists"] is False and out["path"] == "wiki/daily/2026-03-10.md"
    assert "/obsidian-daily" in out["hint"] and "content" not in out
    assert _snapshot(v) == before


def test_daily_obsidian_style_folder(vault):
    v, ops = vault
    _write(v, "Daily/2026-03-10.md", "type: daily", "Obsidian style.\n")
    out = ops.daily_note("")
    assert out["path"] == "Daily/2026-03-10.md" and "Obsidian style." in out["content"]


def test_daily_default_folder_when_none_exists(vault):
    v, ops = vault
    assert ops.daily_note("")["path"] == "wiki/daily/2026-03-10.md"
    (v / "Projects").mkdir()
    assert ops.daily_note("")["path"] == "Daily/2026-03-10.md"
    (v / "wiki").mkdir()
    assert ops.daily_note("")["path"] == "wiki/daily/2026-03-10.md"


def test_daily_folder_map_in_claude_md_wins(vault):
    v, ops = vault
    (v / "_CLAUDE.md").write_text(
        "## Folder Map\n\n| Type | Folder |\n|---|---|\n| Daily note | `Journal/Days/` |\n",
        encoding="utf-8",
    )
    _write(v, "Daily/2026-03-10.md", "type: daily", "Wrong one.\n")
    assert ops.daily_note("")["path"] == "Journal/Days/2026-03-10.md"


@pytest.mark.parametrize("bad", ["tomorrow", "2026-13-01", "2026-02-30", "03/10/2026", "2026-3-1"])
def test_daily_bad_date_is_a_clear_error(vault, bad):
    v, ops = vault
    out = ops.daily_note(bad)
    assert "error" in out and "exists" not in out


def test_daily_content_is_capped(vault):
    v, ops = vault
    _write(v, "wiki/daily/2026-03-10.md", "type: daily", "x" * 9000)
    out = ops.daily_note("today")
    assert len(out["content"]) == 8000 and out["truncated"] is True
    assert out["total_chars"] > 9000


@pytest.mark.parametrize("style,folder", [("obsidian", "Daily"), ("wiki", "wiki/daily")])
def test_daily_folder_from_bootstrapped_claude_md(vault, tmp_path, style, folder):
    """A vault built by bootstrap_vault.py writes | `Daily/` | ... `YYYY-MM-DD.md` |.

    The folder sits in the first cell. The backticked file name in the second
    cell must not be read as the folder (#483)."""
    import subprocess

    v, ops = vault
    subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "bootstrap_vault.py"),
         "--path", str(v), "--name", "Test User", "--preset", "creator",
         "--style", style, "--force"],
        check=True, capture_output=True,
    )
    assert "`YYYY-MM-DD.md`" in (v / "_CLAUDE.md").read_text(encoding="utf-8")
    assert ops.daily_note("")["path"] == f"{folder}/2026-03-10.md"


def test_daily_folder_map_template_row(vault):
    """The row as references/claude-md-template.md ships it."""
    v, ops = vault
    row = next(line for line in (REPO_ROOT / "references" / "claude-md-template.md")
               .read_text(encoding="utf-8").splitlines() if line.startswith("| `Daily/`"))
    (v / "_CLAUDE.md").write_text(f"| Folder | Purpose |\n|---|---|\n{row}\n", encoding="utf-8")
    assert ops.daily_note("")["path"] == "Daily/2026-03-10.md"


def test_daily_folder_map_file_name_only_is_ignored(vault):
    """A Daily row naming only a file falls back to the folders on disk."""
    v, ops = vault
    (v / "_CLAUDE.md").write_text(
        "| Type | Folder |\n|---|---|\n| Daily note | `YYYY-MM-DD.md` |\n", encoding="utf-8")
    _write(v, "Daily/2026-03-10.md", "type: daily", "On disk.\n")
    assert ops.daily_note("")["path"] == "Daily/2026-03-10.md"
