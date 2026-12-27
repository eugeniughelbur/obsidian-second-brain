"""update_note's set_fields must leave frontmatter that YAML can still read (#508).

It wrote every field as a raw `key: value` line. On a key with a block list the
old items stayed behind and YAML folded them into one string; a value with a
colon made the whole block invalid. Both were reported as a clean update.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "integrations" / "obsidian-mcp-server"))

NOTE = """---
type: project
date: 2026-12-01
tags:
  - project
  - billing
aliases:
- Old Billing
topics: [money, tools]
related-people: ["[[People/Alex]]"]
relations:
  part-of: "[[Finance]]"
summary: >
  A long
  summary.
status: active
ai-first: true
---

## For future agent
Billing rewrite project.
"""


@pytest.fixture()
def note(tmp_path, monkeypatch):
    root = tmp_path / "vault"
    root.mkdir()
    path = root / "Billing.md"
    path.write_text(NOTE, encoding="utf-8")
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(root))
    monkeypatch.delenv("OBSIDIAN_POST_WRITE_CMD", raising=False)
    import vault_ops
    importlib.reload(vault_ops)
    return path, vault_ops


def _frontmatter(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8").split("---\n")[1])


@pytest.mark.parametrize("key", [
    "tags", "aliases", "topics", "related-people", "relations", "summary",
])
def test_a_key_that_is_not_a_scalar_is_refused(note, key):
    path, vault_ops = note
    before = path.read_bytes()
    result = vault_ops.update_note("Billing.md", set_fields={key: "urgent", "owner": "alex"})
    assert key in result["error"]
    assert path.read_bytes() == before


@pytest.mark.parametrize("tags", [
    "tags:\n# note\n- a",
    "tags:\n  # team labels\n  - project\n  - billing",
    "tags: # team labels\n\n# also used by search\n- project\n- billing",
    "tags: [project, billing] # team labels",
])
def test_comments_do_not_hide_a_list(note, tags):
    path, vault_ops = note
    path.write_text(NOTE.replace("tags:\n  - project\n  - billing", tags), encoding="utf-8")
    before = path.read_bytes()
    result = vault_ops.update_note("Billing.md", set_fields={"tags": "urgent"})
    assert "tags" in result["error"]
    assert path.read_bytes() == before


def test_a_comment_after_a_scalar_does_not_block_the_edit(note):
    path, vault_ops = note
    text = NOTE.replace("status: active", "status: active\n  # keep this comment")
    path.write_text(text, encoding="utf-8")
    result = vault_ops.update_note("Billing.md", set_fields={"status": "review"})
    assert "error" not in result
    assert _frontmatter(path)["status"] == "review"
    assert "  # keep this comment" in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("updated", [
    "updated:\n  - 2026-12-01\n  - 2026-12-02",
    "updated: [2026-12-01, 2026-12-02] # history",
    '"updated": [2026-12-01, 2026-12-02]',
    "'updated':\n  # history\n  - 2026-12-01",
    "updated: &history [2026-12-01, 2026-12-02]\ndates: *history",
    "dates: &history [2026-12-01, 2026-12-02]\nupdated: *history",
])
def test_append_refuses_to_stamp_a_list_valued_updated(note, updated):
    path, vault_ops = note
    text = NOTE.replace("status: active", updated)
    path.write_text(text, encoding="utf-8")
    before = path.read_bytes()
    result = vault_ops.update_note("Billing.md", append="New information")
    assert "updated" in result["error"]
    assert path.read_bytes() == before
    assert not (path.parent / "log.md").exists()


def test_quoted_scalar_key_is_edited_in_place(note):
    path, vault_ops = note
    text = NOTE.replace("status: active", '"status": active')
    path.write_text(text, encoding="utf-8")
    result = vault_ops.update_note("Billing.md", set_fields={"status": "review"})
    assert "error" not in result
    after = path.read_text(encoding="utf-8")
    assert '"status": review' in after
    assert "\nstatus:" not in after


@pytest.mark.parametrize("value", [
    "Decision: move to Stripe",
    "Next:",
    "Pay #42 first",
    "[a, @b]",
    "[Issue #42]",
    "[#508]",
    "[Decision: move to Stripe]",
    '["[[Kim]]", :guest]',
    "[[Alex Kim]]",
    "[draft] plan [v2]",
    "- not a list",
    "@alex",
    "*starred*",
    'She said "ship it": done',
    "It's here: C:\\new",
    "'quoted' start",
    "two\nlines: here",
])
def test_a_value_reads_back_as_it_was_given(note, value):
    path, vault_ops = note
    result = vault_ops.update_note("Billing.md", set_fields={"note": value, "status": value})
    assert "error" not in result
    after = _frontmatter(path)
    assert (after["note"], after["status"]) == (value, value)
    assert after["tags"] == ["project", "billing"]


@pytest.mark.parametrize("value", [
    "alex", "true", "-5", "2026-12-27", "https://example.com/a#b", '"[[Alex Kim]]"', "'a: b'", "[a, b]",
])
def test_a_value_yaml_can_already_read_is_not_touched(note, value):
    path, vault_ops = note
    vault_ops.update_note("Billing.md", set_fields={"note": value})
    assert f"\nnote: {value}\n" in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("value, expected", [
    ("[money, billing]", ["money", "billing"]),
    ('[a, "@b"]', ["a", "@b"]),
])
def test_an_inline_list_can_be_replaced_by_an_inline_list(note, value, expected):
    path, vault_ops = note
    result = vault_ops.update_note("Billing.md", set_fields={"topics": value})
    assert "error" not in result
    assert _frontmatter(path)["topics"] == expected


def test_an_inline_list_of_quoted_wikilinks_stays_a_list(note):
    path, vault_ops = note
    value = '["[[People/Patel, Sam]]", "[[People/Kim]]"]'
    result = vault_ops.update_note("Billing.md", set_fields={"related-people": value})
    assert "error" not in result
    assert _frontmatter(path)["related-people"] == ["[[People/Patel, Sam]]", "[[People/Kim]]"]


def test_inline_list_replacement_keeps_quoted_hashes_and_the_trailing_comment(note):
    path, vault_ops = note
    text = NOTE.replace("[money, tools]", "[money, tools]  # keep [this]")
    path.write_text(text, encoding="utf-8")
    value = """['Sam''s #1', "[[Billing#Status]]", project]"""
    result = vault_ops.update_note("Billing.md", set_fields={"topics": value})
    assert "error" not in result
    assert _frontmatter(path)["topics"] == ["Sam's #1", "[[Billing#Status]]", "project"]
    assert f"topics: {value}  # keep [this]" in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("value", ["[a, @b]", "[Issue #42]", '["[[Kim]]", :guest]'])
def test_bracketed_text_cannot_replace_a_list(note, value):
    path, vault_ops = note
    before = path.read_bytes()
    result = vault_ops.update_note("Billing.md", set_fields={"topics": value})
    assert "topics" in result["error"]
    assert path.read_bytes() == before
