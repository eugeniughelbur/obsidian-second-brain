"""Research notes keep readable fields, whatever the title looks like."""

from __future__ import annotations

from datetime import datetime
from unittest.mock import patch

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


def test_same_slug_keeps_both_topics_and_refreshes_the_right_one(vault):
    def save(topic, body):
        return vault.write_note("research", topic, {"type": "research", "topic": topic}, body)

    with patch.object(vault, "datetime") as clock:
        clock.now.return_value = datetime(2026, 3, 10)
        first = save("C++ performance", "First report")
        original = first.read_bytes()
        second = save("C# performance", "Second report")
        assert first.name == "2026-03-10 - c performance.md"
        assert first.read_bytes() == original
        assert _fields(second)["topic"] == "C# performance"
        assert save("C# performance", "Updated report") == second
        assert "Updated report" in second.read_text(encoding="utf-8")
        assert first.read_bytes() == original


@pytest.mark.parametrize("command, key", [("youtube", "video-id"), ("podcast", "guid")])
def test_identical_titles_have_distinct_notes(vault, command, key):
    def save(source_id):
        fields = {"type": command, key: source_id}
        return vault.write_note(command, "Weekly update", fields, "Summary")

    with patch.object(vault, "datetime") as clock:
        clock.now.return_value = datetime(2026, 3, 10)
        first = save("a1b2c3d4e5f")
        second = save("g6h7i8j9k0l")
        assert first != second
        assert save("a1b2c3d4e5f") == first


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
