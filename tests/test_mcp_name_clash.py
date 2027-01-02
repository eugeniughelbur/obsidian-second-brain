"""A name that matches several notes lists candidates and never picks one.

Covers obsidian_backlinks, obsidian_path and `link_graph.py --scope`, which
share one matcher (link_graph.resolve_note_ref). Synthetic notes only. The
test_guard_* tests hold asserts that are true on both old and new behavior.
"""

from __future__ import annotations

import importlib
import json
import subprocess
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
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in root.rglob("*")
        if p.is_file()
    }


@pytest.fixture()
def vault(tmp_path, monkeypatch):
    v = tmp_path / "vault"
    v.mkdir()
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(v))
    import vault_ops

    importlib.reload(vault_ops)
    vault_ops._GRAPH_CACHE.clear()
    return v, vault_ops


@pytest.fixture()
def twins(vault):
    v, ops = vault
    _write(v, "People/Alex.md", "type: person", "I am the person.\n")
    _write(v, "Clients/Alex.md", "type: client", "I am the client.\n")
    _write(v, "Projects/Solo.md", "type: project", "Only one of me.\n")
    _write(v, "Daily/one.md", body="Talked to [[Alex]] and [[Solo]].\n")
    _write(v, "Daily/two.md", body="Met [[People/Alex]].\n")
    _write(v, "Daily/three.md", body="Invoice for [[Clients/Alex]].\n")
    return v, ops


def _unchanged(v: Path, before: dict):
    after = _snapshot(v)
    assert after == before


# ---- backlinks ------------------------------------------------------------


def test_backlinks_two_matches_returns_candidates(twins):
    v, ops = twins
    got = ops.backlinks("Alex")
    assert got["ambiguous"] is True
    assert got["candidates"] == ["Clients/Alex.md", "People/Alex.md"]
    assert got["candidate_count"] == 2
    assert "exact vault-relative path" in got["error"]
    assert "backlinks" not in got and "count" not in got


def test_backlinks_alias_clash_is_ambiguous(vault):
    v, ops = vault
    _write(v, "People/Alexander.md", "type: person\naliases: [Alex]")
    _write(v, "Clients/Alex Corp.md", "type: client\naliases: [Alex]")
    _write(v, "Daily/one.md", body="See [[Alex]].\n")
    got = ops.backlinks("Alex")
    assert got["ambiguous"] is True
    assert got["candidates"] == ["Clients/Alex Corp.md", "People/Alexander.md"]


def test_backlinks_one_match_still_works(twins):
    v, ops = twins
    got = ops.backlinks("Solo")
    assert got.get("ambiguous") is None
    assert got["backlinks"] == ["Daily/one.md"]
    assert got["count"] == 1


def test_backlinks_unique_alias_resolves_to_its_note(vault):
    v, ops = vault
    _write(v, "People/Alexander.md", "type: person\naliases: [Lex]")
    _write(v, "Daily/one.md", body="See [[Alexander]].\n")
    got = ops.backlinks("Lex")
    assert got["backlinks"] == ["Daily/one.md"]


def test_backlinks_counts_links_written_with_a_unique_alias(vault):
    v, ops = vault
    _write(
        v,
        "People/Alexander.md",
        'type: person\naliases: [Lex, "Alex K"]',
        body="Self mention [[Lex]].\n",
    )
    _write(v, "Daily/one.md", body="See [[Alexander]].\n")
    _write(v, "Daily/two.md", body="Met [[Lex|him]] and [[Alex K#Notes]].\n")
    _write(v, "Daily/wrong_folder.md", body="Unrelated [[Other/Lex]].\n")
    for query in ("Alexander", "People/Alexander.md", "Lex"):
        got = ops.backlinks(query)
        assert got["backlinks"] == ["Daily/one.md", "Daily/two.md"]
        assert got["count"] == 2
        assert got["target"] == "alexander"


def test_backlinks_ignores_links_to_a_shared_alias(vault):
    v, ops = vault
    _write(v, "People/Alexander.md", "type: person\naliases: [Alex]")
    _write(v, "Clients/Alex Corp.md", "type: client\naliases: [Alex]")
    _write(v, "Daily/ambiguous.md", body="See [[Alex]].\n")
    _write(v, "Daily/exact.md", body="See [[Alexander]].\n")
    got = ops.backlinks("Alexander")
    assert got["backlinks"] == ["Daily/exact.md"]
    assert got["count"] == 1


def test_backlinks_shared_stem_counts_unique_alias_but_not_bare_stem(vault):
    v, ops = vault
    _write(v, "People/Alex.md", "type: person\naliases: [Alex Smith]")
    _write(v, "Clients/Alex.md", "type: client")
    _write(v, "Daily/bare.md", body="Met [[Alex]].\n")
    _write(v, "Daily/folder.md", body="Met [[People/Alex]].\n")
    _write(v, "Daily/alias.md", body="Met [[Alex Smith]].\n")
    for query in ("People/Alex.md", "Alex Smith"):
        got = ops.backlinks(query)
        assert got["backlinks"] == ["Daily/alias.md", "Daily/folder.md"]
        assert got["count"] == 2
        assert "share this name" in got["note"]


def test_backlinks_scalar_block_numeric_and_unicode_aliases(vault):
    v, ops = vault
    _write(v, "Concepts/Canonical.md", "type: concept\naliases: Old Name")
    _write(v, "Concepts/Founder.md", "type: concept\naliases:\n  - Gr\u00fcnder\n  - 0")
    _write(v, "Daily/one.md", body="Ref [[Old Name]].\n")
    _write(v, "Daily/two.md", body="Ref [[Gru\u0308nder]] and `[[Old Name]]`.\n")
    _write(v, "Daily/three.md", body="Ref [[0]].\n")
    assert ops.backlinks("Canonical")["backlinks"] == ["Daily/one.md"]
    assert ops.backlinks("Founder")["backlinks"] == ["Daily/three.md", "Daily/two.md"]
    assert ops.backlinks("0")["backlinks"] == ["Daily/three.md", "Daily/two.md"]


def test_backlinks_export_and_trash_copies_are_not_candidates(vault):
    v, ops = vault
    _write(v, "People/Alex.md", "type: person")
    _write(v, "_export/People/Alex.md", "type: person")
    _write(v, ".trash/Alex.md", "type: person")
    _write(v, "Daily/one.md", body="Met [[Alex]].\n")
    got = ops.backlinks("Alex")
    assert got.get("ambiguous") is None
    assert got["backlinks"] == ["Daily/one.md"]


def test_backlinks_candidate_cap(vault):
    v, ops = vault
    for i in range(12):
        _write(v, f"Folder{i:02d}/Alex.md", "type: note")
    got = ops.backlinks("Alex")
    assert got["ambiguous"] is True
    assert len(got["candidates"]) == 10
    assert got["candidate_count"] == 12
    assert got["candidates"] == sorted(got["candidates"])
    assert "12 notes" in got["error"]


def test_backlinks_exact_path_wins_over_the_shared_title(twins):
    v, ops = twins
    got = ops.backlinks("People/Alex.md")
    assert got.get("ambiguous") is None
    # Only the link that names the folder is certainly this note; the bare
    # [[Alex]] in Daily/one.md could mean either twin, so it is not claimed.
    assert got["backlinks"] == ["Daily/two.md"]
    assert "share this name" in got["note"]
    other = ops.backlinks("Clients/Alex")
    assert other["backlinks"] == ["Daily/three.md"]


def test_backlinks_exact_path_of_unique_note_keeps_every_link(vault):
    v, ops = vault
    _write(v, "Projects/Solo.md", "type: project")
    _write(v, "Daily/one.md", body="[[Solo]]\n")
    _write(v, "Daily/two.md", body="[[Projects/Solo]]\n")
    got = ops.backlinks("Projects/Solo.md")
    assert got["backlinks"] == ["Daily/one.md", "Daily/two.md"]
    assert "note" not in got


def test_guard_ambiguous_calls_leave_every_candidate_unchanged(twins):
    v, ops = twins
    before = _snapshot(v)
    ops.backlinks("Alex")
    ops.link_path("Alex", "Solo")
    _graph(v, "Alex")
    _unchanged(v, before)


def test_guard_backlinks_to_a_wanted_note_still_counted(vault):
    v, ops = vault
    _write(v, "Daily/one.md", body="See [[Ghost Note]].\n")
    got = ops.backlinks("Ghost Note")
    assert got["backlinks"] == ["Daily/one.md"]


# ---- obsidian_path --------------------------------------------------------


def test_path_candidate_cap(vault):
    v, ops = vault
    _write(v, "Alpha.md", body="[[Twin]]\n")
    for i in range(12):
        _write(v, f"F{i:02d}/Twin.md", "type: note")
    got = ops.link_path("Twin", "Alpha")
    assert got["ambiguous"] == "source"
    assert len(got["candidates"]) == 10
    assert got["candidate_count"] == 12


def test_guard_path_two_matches_has_no_count_key(twins):
    v, ops = twins
    got = ops.link_path("Alex", "Solo")
    assert got["candidates"] == ["Clients/Alex.md", "People/Alex.md"]
    assert "candidate_count" not in got


# ---- link_graph --scope ---------------------------------------------------


def _graph(v: Path, scope: str | None = None, *extra: str):
    args = [sys.executable, "scripts/link_graph.py", "--path", str(v), *extra]
    if scope is not None:
        args += ["--scope", scope]
    res = subprocess.run(
        args, cwd=REPO_ROOT, check=False, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def test_scope_two_matches_returns_candidates_and_no_graph(twins):
    v, _ = twins
    got = _graph(v, "Alex")
    assert got["ambiguous"] is True
    assert got["candidates"] == ["Clients/Alex.md", "People/Alex.md"]
    assert got["nodes"] == [] and got["edges"] == []
    assert "exact vault-relative path" in got["error"]


def test_scope_ambiguous_lint_also_reports_candidates(twins):
    v, _ = twins
    got = _graph(v, "Alex", "--lint")
    assert got["ambiguous"] is True
    assert "findings" not in got


def test_scope_exact_path_wins_over_the_shared_title(twins):
    v, _ = twins
    got = _graph(v, "People/Alex.md")
    assert got.get("ambiguous") is None
    paths = {n["path"] for n in got["nodes"]}
    assert "People/Alex.md" in paths and "Clients/Alex.md" not in paths


def test_scope_one_match_still_works(twins):
    v, _ = twins
    got = _graph(v, "Solo")
    assert got.get("ambiguous") is None
    assert {n["path"] for n in got["nodes"]} >= {"Projects/Solo.md", "Daily/one.md"}


def test_scope_export_and_trash_copies_are_not_candidates(vault):
    v, _ = vault
    _write(v, "People/Alex.md", "type: person")
    _write(v, "_export/Alex.md", "type: person")
    _write(v, ".trash/Alex.md", "type: person")
    got = _graph(v, "Alex")
    assert got.get("ambiguous") is None
    assert [n["path"] for n in got["nodes"]] == ["People/Alex.md"]


def test_scope_candidate_cap(vault):
    v, _ = vault
    for i in range(12):
        _write(v, f"Folder{i:02d}/Alex.md", "type: note")
    got = _graph(v, "Alex")
    assert len(got["candidates"]) == 10
    assert got["candidate_count"] == 12


def test_guard_scope_unknown_name_is_an_empty_graph(twins):
    v, _ = twins
    got = _graph(v, "Nobody")
    assert got["nodes"] == []
    assert got.get("ambiguous") is None


# ---- tools that only take exact paths -------------------------------------


def test_guard_exact_path_tools_never_pick_a_note_by_name(twins):
    """read/update/replace/move/validate have no name lookup, so a bare name
    that matches two notes reads and writes nothing."""
    v, ops = twins
    before = _snapshot(v)
    assert "error" in ops.read_note("Alex")
    assert "error" in ops.update_note("Alex", append="x")
    assert "error" in ops.replace_text("Alex", "I am", "You are")
    assert "error" in ops.move_note("Alex", "Archive/Alex.md")
    assert "error" in ops.validate_note("Alex")
    assert ops.read_notes(["Alex"])["notes"][0].get("error")
    _unchanged(v, before)


def test_guard_save_note_never_updates_an_existing_note_by_title(twins):
    v, ops = twins
    before = _snapshot(v)
    got = ops.save_note("Alex", "new facts", path="People/Alex.md")
    assert "error" in got and "already exists" in got["error"]
    _unchanged(v, before)
