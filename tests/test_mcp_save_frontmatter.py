"""save_note with content that already has a frontmatter block (#458).

An agent that wants fields save_note has no argument for (`status`, `sources`)
passes a whole note, frontmatter included. save_note wrote its own block in
front of it, so the note had two blocks and only the first was parsed: the
caller's `status: open` and `sources:` were lost, and with `summary` set the
note also had two `## For future agent` sections. Fixture names are synthetic.
"""

from __future__ import annotations

import importlib
import sys
from datetime import datetime
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "integrations" / "obsidian-mcp-server"))

# The content from the issue's reproduction, unchanged.
FULL_NOTE = (
    "---\n"
    "type: conflict\n"
    "date: 2026-12-08\n"
    "tags:\n"
    "  - conflict\n"
    "  - decision\n"
    "status: open\n"
    "sources:\n"
    '  - "[[Tools/A]]"\n'
    "ai-first: true\n"
    "---\n"
    "\n"
    "## For future agent\n"
    "Open conflict between A and B.\n"
    "\n"
    "# Conflict - A versus B\n"
    "\n"
    "Body text.\n"
)


@pytest.fixture()
def vault(tmp_path, monkeypatch):
    root = tmp_path / "vault"
    (root / "Knowledge").mkdir(parents=True)
    (root / "index.md").write_text("# Index\n\n## Knowledge/\n\n", encoding="utf-8")
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(root))
    monkeypatch.delenv("OBSIDIAN_BOOKKEEPING", raising=False)
    monkeypatch.delenv("OBSIDIAN_POST_WRITE_CMD", raising=False)
    import vault_ops
    importlib.reload(vault_ops)
    return root, vault_ops


def _fence_lines(text: str) -> int:
    return sum(1 for line in text.splitlines() if line.strip() == "---")


@pytest.mark.parametrize("summary", [None, "Open conflict between A and B."], ids=["no-summary", "summary"])
def test_content_with_frontmatter_gives_one_block_and_one_preamble(vault, summary):
    root, ops = vault
    result = ops.save_note(
        "Conflict - repro",
        FULL_NOTE,
        note_type="conflict",
        tags=["conflict", "decision"],
        path="Knowledge/Conflict - repro.md",
        summary=summary,
    )
    assert "error" not in result, result
    text = (root / result["saved"]).read_text(encoding="utf-8")

    assert text.startswith("---\n"), text
    assert _fence_lines(text) == 2, text
    assert text.count("## For future agent") == 1, text
    fields = ops._fm_fields(text)
    assert fields["status"] == "open"
    assert fields["sources"] == ["[[Tools/A]]"]
    assert fields["type"] == "conflict"
    assert fields["date"] == "2026-12-08", "the caller's date is kept"
    assert fields["tags"] == ["conflict", "decision"]
    assert fields["ai-first"] == "true"
    assert fields["source"] == "mcp", "a missing tool field is still added"
    for key in ("type:", "date:", "tags:", "ai-first:"):
        assert text.count(f"\n{key}") == 1, f"{key} written twice:\n{text}"
    assert "# Conflict - A versus B" in text and "Body text." in text
    issues = " ".join(result["validation"]["issues"])
    assert "frontmatter" not in issues and "preamble" not in issues, result["validation"]


def test_missing_fields_are_filled_from_the_arguments(vault):
    root, ops = vault
    result = ops.save_note(
        "Partial",
        "---\nstatus: open\n---\n\nA conflict summary sentence.\n\n## Detail\n\nMore.",
        note_type="conflict",
        tags=["conflict"],
        path="Knowledge/Partial.md",
    )
    text = (root / result["saved"]).read_text(encoding="utf-8")
    today = datetime.now().strftime("%Y-%m-%d")
    assert text.startswith(
        "---\nstatus: open\ntype: conflict\ndate: " + today
        + "\ntags:\n  - conflict\nai-first: true\nsource: mcp\n---\n\n"
        "## For future agent\nA conflict summary sentence.\n"
    ), text
    assert _fence_lines(text) == 2, text


def test_caller_type_and_tags_win_and_reach_the_index_line(vault):
    root, ops = vault
    result = ops.save_note(
        "Typed",
        "---\ntype: synthesis\ntags: [synthesis]\n---\n\nA synthesis summary sentence.",
        path="Knowledge/Typed.md",
    )
    text = (root / result["saved"]).read_text(encoding="utf-8")
    fields = ops._fm_fields(text)
    assert fields["type"] == "synthesis" and fields["tags"] == ["synthesis"], text
    assert text.count("\ntype:") == 1 and text.count("\ntags:") == 1, text
    index = (root / "index.md").read_text(encoding="utf-8")
    assert "[[Knowledge/Typed]] - `type: synthesis`, saved" in index, index
    assert index.rstrip().endswith("A synthesis summary sentence."), "the index excerpt is the body, not '---'"


def test_content_without_frontmatter_is_written_as_before(vault):
    root, ops = vault
    result = ops.save_note("Plain", "Plain summary.")
    text = (root / result["saved"]).read_text(encoding="utf-8")
    today = datetime.now().strftime("%Y-%m-%d")
    assert text == (
        f"---\ntype: note\ndate: {today}\ntags:\n  - note\nai-first: true\nsource: mcp\n---\n\n"
        "## For future agent\nPlain summary.\n"
    )
