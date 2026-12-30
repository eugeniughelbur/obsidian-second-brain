"""Research notes keep readable fields, whatever the title looks like."""

from __future__ import annotations

import pytest
import yaml


@pytest.fixture
def vault(monkeypatch, tmp_path):
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(tmp_path))
    from scripts.research.lib import vault as module

    monkeypatch.setattr(module, "VAULT_PATH", tmp_path)
    return module


def _fields(path):
    return yaml.safe_load(path.read_text(encoding="utf-8").split("---\n")[1])


@pytest.mark.parametrize("title", [
    "*NEW* update is here",
    "@someone explains it",
    "- a dash first",
    "& more",
    "!important",
    "| pipe",
    "> quote",
    "% done",
    "`code` tips",
    "? why",
    'Say "hi" \\o/',
    "Path: C\\new",
    "two\nlines",
    "tab\there",
    "Yes",
    "null",
    "~",
    "2026-13-45",
])
def test_an_odd_title_reads_back_as_written(vault, title):
    path = vault.write_note("youtube", "t", {"type": "youtube", "title": title, "tags": [title]}, "Body")

    assert _fields(path) == {"type": "youtube", "title": title, "tags": [title]}


@pytest.mark.parametrize("value", [
    "Me at the zoo", "50% off, really", "C\\new", "2026-12-30", "1984", "3.14", "", "youtube",
])
def test_a_value_that_was_fine_is_written_as_before(vault, value):
    """No new quotes: Obsidian would turn a date or number property into text."""
    assert vault._yaml_kv("key", value) == f"key: {value}"
