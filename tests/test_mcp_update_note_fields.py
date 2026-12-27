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


@pytest.mark.parametrize("key", ["tags", "aliases", "topics", "relations", "summary"])
def test_a_key_that_is_not_a_scalar_is_refused(note, key):
    path, vault_ops = note
    result = vault_ops.update_note("Billing.md", set_fields={key: "urgent", "owner": "alex"})
    assert key in result["error"]
    assert path.read_text(encoding="utf-8") == NOTE


@pytest.mark.parametrize("value", [
    "Decision: move to Stripe",
    "Next:",
    "Pay #42 first",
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


def test_an_inline_list_can_be_replaced_by_an_inline_list(note):
    path, vault_ops = note
    vault_ops.update_note("Billing.md", set_fields={"topics": "[money, billing]"})
    assert _frontmatter(path)["topics"] == ["money", "billing"]
