"""obsidian_query, obsidian_read_notes and obsidian_path (vault_ops layer).

Synthetic notes only. Each test names the behavior it pins; the guard tests at
the bottom hold asserts that are true on both old and new behavior.
"""

from __future__ import annotations

import importlib
import json
import os
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "integrations" / "obsidian-mcp-server"))
sys.path.insert(0, str(REPO_ROOT / "scripts"))


def _write(root: Path, rel: str, fm: str = "", body: str = "body\n", mtime: float | None = None):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    text = f"---\n{fm}\n---\n\n{body}" if fm else body
    p.write_text(text, encoding="utf-8")
    if mtime is not None:
        os.utime(p, (mtime, mtime))
    return p


@pytest.fixture()
def vault(tmp_path, monkeypatch):
    v = tmp_path / "vault"
    v.mkdir()
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(v))
    import vault_ops

    importlib.reload(vault_ops)
    vault_ops._GRAPH_CACHE.clear()
    return v, vault_ops


def _paths(res):
    return [r["path"] for r in res["results"]]


@pytest.fixture()
def corpus(vault):
    v, ops = vault
    _write(v, "wiki/a.md", "type: person\ndate: 2026-01-10\nupdated: 2026-12-03\n"
           "tags: [crew, alpha]\nstatus: active\nteam: Red")
    _write(v, "wiki/b.md", "type: person\ndate: 2026-02-10\ntags:\n  - crew\nstatus: archived")
    _write(v, "wiki/c.md", "type: project\ndate: 2026-03-10\nupdated: 2026-11-01\n"
           "tags: [alpha]\nstatus: superseded\nteam: \"red\"")
    _write(v, "Projects/d.md", "type: project\ndate: 2026-04-10\ntags: [crew, alpha]")
    _write(v, "_export/old.md", "type: person\ndate: 2026-05-10\ntags: [crew]")
    _write(v, ".trash/gone.md", "type: person\ndate: 2026-05-11\ntags: [crew]")
    return v, ops


def test_filter_type(corpus):
    _, ops = corpus
    got = _paths(ops.query_notes(type="PERSON"))
    assert got == ["wiki/a.md"]  # b is archived, so faded


def test_filter_tags_requires_all(corpus):
    _, ops = corpus
    both = ops.query_notes(tags=["crew", "alpha"], include_faded=True)
    assert set(_paths(both)) == {"wiki/a.md", "Projects/d.md"}  # b has crew only, c alpha only
    assert set(_paths(ops.query_notes(tags=["#CREW"]))) == {"wiki/a.md", "Projects/d.md"}


def test_filter_status_explicit_can_name_a_faded_one(corpus):
    _, ops = corpus
    assert _paths(ops.query_notes(status="archived")) == ["wiki/b.md"]
    assert _paths(ops.query_notes(status="Active")) == ["wiki/a.md"]


def test_filter_fields_case_insensitive(corpus):
    _, ops = corpus
    got = ops.query_notes(fields={"team": "RED"}, include_faded=True)
    assert set(_paths(got)) == {"wiki/a.md", "wiki/c.md"}
    assert ops.query_notes(fields={"team": "red", "missing": "x"})["total"] == 0


def test_filter_date_range_uses_date_field(corpus):
    _, ops = corpus
    got = ops.query_notes(date_from="2026-02-01", date_to="2026-03-31", include_faded=True)
    assert set(_paths(got)) == {"wiki/b.md", "wiki/c.md"}
    only_from = ops.query_notes(date_from="2026-04-10")
    assert _paths(only_from) == ["Projects/d.md"]


def test_filter_folder_prefix(corpus):
    _, ops = corpus
    assert _paths(ops.query_notes(folder="Projects")) == ["Projects/d.md"]
    assert _paths(ops.query_notes(folder="projects/")) == ["Projects/d.md"]
    assert ops.query_notes(folder="Proj")["total"] == 0  # a folder, not a raw string prefix


def test_combined_filters(corpus):
    _, ops = corpus
    got = ops.query_notes(type="person", tags=["alpha"], fields={"team": "red"},
                          changed_since="2026-12-01")
    assert _paths(got) == ["wiki/a.md"]
    assert ops.query_notes(type="project", tags=["crew"], folder="wiki")["total"] == 0


def test_skip_set_never_returns_export_or_trash(corpus):
    _, ops = corpus
    every = ops.query_notes(include_faded=True, limit=100)
    assert not [p for p in _paths(every) if p.startswith(("_export", ".trash"))]
    assert ops.query_notes(folder="_export")["total"] == 0
    assert ops.query_notes(folder=".trash")["total"] == 0
    assert ops.query_notes(tags=["crew"], include_faded=True)["total"] == 3


def test_faded_hidden_by_default_and_shown_with_flag(corpus):
    _, ops = corpus
    default = set(_paths(ops.query_notes(limit=100)))
    assert "wiki/b.md" not in default and "wiki/c.md" not in default
    shown = set(_paths(ops.query_notes(include_faded=True, limit=100)))
    assert {"wiki/b.md", "wiki/c.md"} <= shown


def test_changed_since_alone_returns_newest_first(vault):
    v, ops = vault
    _write(v, "n1.md", "type: note\ndate: 2026-06-01\nupdated: 2026-12-05")
    _write(v, "n2.md", "type: note\ndate: 2026-12-04")
    _write(v, "n3.md", "type: note\ndate: 2026-06-01\nupdated: 2026-12-02")
    _write(v, "n4.md", "type: note\ndate: 2026-01-01\nupdated: 2026-11-30")
    got = ops.query_notes(changed_since="2026-12-01")
    assert _paths(got) == ["n1.md", "n2.md", "n3.md"]


def test_changed_since_precedence_updated_over_date(vault):
    v, ops = vault
    # old updated wins over a newer date: the note last held true in January
    _write(v, "stale.md", "type: note\ndate: 2026-12-05\nupdated: 2026-01-05")
    assert ops.query_notes(changed_since="2026-12-01")["total"] == 0


def test_changed_since_falls_back_to_mtime(vault):
    import datetime

    v, ops = vault
    recent = datetime.datetime(2026, 12, 4, 12).timestamp()
    old = datetime.datetime(2026, 1, 4, 12).timestamp()
    _write(v, "m_new.md", "type: note", mtime=recent)
    _write(v, "m_old.md", "type: note", mtime=old)
    assert _paths(ops.query_notes(changed_since="2026-12-01")) == ["m_new.md"]


def test_sort_modes(vault):
    v, ops = vault
    _write(v, "b.md", "type: note\ndate: 2026-03-01\nupdated: 2026-03-02")
    _write(v, "a.md", "type: note\ndate: 2026-01-01\nupdated: 2026-09-01")
    _write(v, "c.md", "type: note", mtime=1_500_000_000)  # 2017, no dates
    assert _paths(ops.query_notes(sort="updated"))[:2] == ["a.md", "b.md"]
    by_date = _paths(ops.query_notes(sort="date"))
    assert by_date == ["b.md", "a.md", "c.md"]  # undated last
    assert _paths(ops.query_notes(sort="title")) == ["a.md", "b.md", "c.md"]


def test_limit_default_cap_and_truncated_flag(vault):
    v, ops = vault
    for i in range(130):
        _write(v, f"n{i:03}.md", "type: note\ndate: 2026-01-01")
    default = ops.query_notes()
    assert default["returned"] == 20 and default["total"] == 130 and default["truncated"] is True
    huge = ops.query_notes(limit=100_000)
    assert huge["returned"] == 100 and huge["truncated"] is True
    small = ops.query_notes(type="note", limit=0)
    assert small["returned"] == 1
    full = ops.query_notes(limit=100, date_from="2026-01-01", fields={"type": "note"})
    assert full["total"] == 130


def test_row_shape(corpus):
    _, ops = corpus
    row = ops.query_notes(type="person")["results"][0]
    assert row == {"path": "wiki/a.md", "title": "a", "type": "person", "date": "2026-01-10",
                   "updated": "2026-12-03", "status": "active", "tags": ["crew", "alpha"]}


def test_bad_arguments_return_errors(vault):
    _, ops = vault
    assert "error" in ops.query_notes(date_from="yesterday")
    assert "error" in ops.query_notes(changed_since="2026-13-45")
    assert "error" in ops.query_notes(sort="random")


def test_query_ignores_symlink_that_escapes_the_vault(vault, tmp_path):
    v, ops = vault
    outside = tmp_path / "outside.md"
    outside.write_text("---\ntype: secret\n---\nx\n", encoding="utf-8")
    try:
        (v / "link.md").symlink_to(outside)
    except OSError:
        pytest.skip("symlinks unavailable")
    _write(v, "ok.md", "type: secret")
    assert _paths(ops.query_notes(type="secret")) == ["ok.md"]


def test_query_folder_cannot_walk_out_of_the_vault(vault, tmp_path):
    v, ops = vault
    (tmp_path / "sibling").mkdir()
    _write(tmp_path / "sibling", "x.md", "type: note")
    _write(v, "in.md", "type: note")
    assert ops.query_notes(folder="../sibling")["total"] == 0
    assert ops.query_notes(folder="..")["total"] == 0


# ---- read_notes ----------------------------------------------------------


def test_read_notes_batch_with_a_bad_path(vault):
    v, ops = vault
    _write(v, "one.md", body="first\n")
    _write(v, "two.md", body="second\n")
    got = ops.read_notes(["one.md", "missing.md", "../escape.md", "two.md"])
    by = {n["path"]: n for n in got["notes"]}
    assert "first" in by["one.md"]["content"] and "second" in by["two.md"]["content"]
    assert "not found" in by["missing.md"]["error"]
    assert "outside the vault" in by["../escape.md"]["error"]
    assert [n["path"] for n in got["notes"]] == ["one.md", "missing.md", "../escape.md", "two.md"]


def test_read_notes_per_note_cap(vault):
    v, ops = vault
    _write(v, "big.md", body="x" * 9_000)
    got = ops.read_notes(["big.md"])
    note = got["notes"][0]
    assert len(note["content"]) == 8_000 and note["truncated"] is True
    assert note["next_offset"] == 8_000 and note["total_chars"] == 9_000
    assert got["truncated"] is True


def test_read_notes_total_cap_skips_the_rest(vault):
    v, ops = vault
    for i in range(10):
        _write(v, f"n{i}.md", body="y" * 7_900)
    got = ops.read_notes([f"n{i}.md" for i in range(10)])
    used = sum(len(n.get("content", "")) for n in got["notes"])
    assert used <= 60_000
    assert any("skipped" in n for n in got["notes"])
    assert got["truncated"] is True


def test_read_notes_rejects_more_than_twenty(vault):
    _, ops = vault
    assert "error" in ops.read_notes([f"{i}.md" for i in range(21)])
    assert "error" in ops.read_notes([])


def test_read_notes_refuses_symlink_escape(vault, tmp_path):
    v, ops = vault
    outside = tmp_path / "outside.md"
    outside.write_text("TOP SECRET", encoding="utf-8")
    try:
        (v / "link.md").symlink_to(outside)
    except OSError:
        pytest.skip("symlinks unavailable")
    got = ops.read_notes(["link.md"])
    assert "TOP SECRET" not in json.dumps(got)
    assert "error" in got["notes"][0]


# ---- link_path -----------------------------------------------------------


@pytest.fixture()
def graph(vault):
    v, ops = vault
    _write(v, "wiki/Alpha.md", "type: note\naliases: [Ayy]", "See [[Beta]].\n")
    _write(v, "wiki/Beta.md", "type: note", "To [[Gamma]].\n")
    _write(v, "wiki/Gamma.md", "type: note", "Nothing out.\n")
    _write(v, "wiki/Delta.md", "type: note", "Points at [[Gamma]] and [[Beta]].\n")
    _write(v, "wiki/Island.md", "type: note", "No links.\n")
    _write(v, "wiki/people/Twin.md", "type: person", "[[Alpha]]\n")
    _write(v, "wiki/orgs/Twin.md", "type: company", "[[Alpha]]\n")
    _write(v, "wiki/Old.md", "type: adr\nrelations:\n  supersedes: [\"[[Gamma]]\"]", "x\n")
    _write(v, "_export/Alpha.md", "type: note", "[[Island]]\n")
    return v, ops


def test_path_found_with_hops_and_titles(graph):
    _, ops = graph
    got = ops.link_path("Alpha", "Gamma")
    assert got["found"] is True and got["hops"] == 2
    assert [p["title"] for p in got["path"]] == ["Alpha", "Beta", "Gamma"]
    assert got["from"] == "wiki/Alpha.md" and got["to"] == "wiki/Gamma.md"


def test_path_reports_each_hops_real_direction(graph):
    _, ops = graph
    steps = ops.link_path("Alpha", "Delta")["steps"]
    # Alpha links Beta (forward); Delta links Beta, so walking Beta -> Delta is backward
    assert [(s["from"], s["to"], s["direction"]) for s in steps] == [
        ("wiki/Alpha.md", "wiki/Beta.md", "forward"),
        ("wiki/Beta.md", "wiki/Delta.md", "backward"),
    ]
    reverse = ops.link_path("Delta", "Alpha")["steps"]
    assert [s["direction"] for s in reverse] == ["forward", "backward"]


def test_path_resolves_by_path_and_alias(graph):
    _, ops = graph
    assert ops.link_path("wiki/Alpha.md", "wiki/Beta")["found"] is True
    got = ops.link_path("Ayy", "Beta")
    assert got["found"] is True and got["from"] == "wiki/Alpha.md"


def test_path_no_path_says_so(graph):
    _, ops = graph
    got = ops.link_path("Alpha", "Island")
    assert got["found"] is False and "no chain" in got["message"]


def test_path_respects_max_hops(graph):
    _, ops = graph
    assert ops.link_path("Alpha", "Gamma", max_hops=1)["found"] is False
    assert ops.link_path("Alpha", "Gamma", max_hops=2)["found"] is True


def test_path_ambiguous_name_returns_candidates(graph):
    _, ops = graph
    got = ops.link_path("Twin", "Alpha")
    assert got["found"] is False and got["ambiguous"] == "source"
    assert got["candidates"] == ["wiki/orgs/Twin.md", "wiki/people/Twin.md"]
    ok = ops.link_path("wiki/people/Twin.md", "Alpha")
    assert ok["found"] is True and ok["hops"] == 1


def test_path_unknown_note(graph):
    _, ops = graph
    got = ops.link_path("Nope", "Alpha")
    assert got["found"] is False and "not found" in got["error"]


def test_path_reports_typed_relation(graph):
    _, ops = graph
    step = ops.link_path("Old", "Gamma")["steps"][0]
    assert step["direction"] == "forward"
    assert step["relations"] == [
        {"type": "supersedes", "from": "wiki/Old.md", "to": "wiki/Gamma.md"}
    ]


def test_path_same_note_is_zero_hops(graph):
    _, ops = graph
    got = ops.link_path("Alpha", "wiki/Alpha.md")
    assert got["found"] is True and got["hops"] == 0 and got["steps"] == []


def test_path_never_walks_through_skipped_dirs(graph):
    _, ops = graph
    # _export/Alpha.md links Island; if it counted, Alpha and Island would connect
    assert ops.link_path("wiki/Alpha.md", "Island")["found"] is False
    assert ops.link_path("_export/Alpha.md", "Island").get("found") is False


def test_path_refuses_refs_that_escape_the_vault(graph, tmp_path):
    _, ops = graph
    (tmp_path / "outside.md").write_text("[[Alpha]]", encoding="utf-8")
    got = ops.link_path("../outside.md", "Alpha")
    assert got["found"] is False


def test_path_cache_refreshes_when_the_vault_changes(graph):
    v, ops = graph
    assert ops.link_path("Alpha", "Island")["found"] is False
    _write(v, "wiki/Bridge.md", "type: note", "[[Alpha]] and [[Island]]\n")
    assert ops.link_path("Alpha", "Island")["found"] is True


# ---- guards (true on old and new code) ------------------------------------


def test_guard_query_on_empty_vault(vault):
    _, ops = vault
    assert ops.query_notes() == {"total": 0, "returned": 0, "truncated": False, "results": []}


def test_guard_json_serializable(graph):
    _, ops = graph
    json.dumps(ops.query_notes())
    json.dumps(ops.read_notes(["wiki/Alpha.md"]))
    json.dumps(ops.link_path("Alpha", "Gamma"))
