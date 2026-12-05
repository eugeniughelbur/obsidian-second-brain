"""Research note writers bypass the PostToolUse hook, so they must clean
banned substitution punctuation before writing to disk.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))


def _ensure_genai_stub() -> None:
    try:
        import google.genai  # noqa: F401

        return
    except ImportError:
        pass
    google_pkg = sys.modules.setdefault("google", types.ModuleType("google"))
    genai = types.ModuleType("google.genai")
    genai.types = types.ModuleType("google.genai.types")
    google_pkg.genai = genai
    sys.modules["google.genai"] = genai
    sys.modules["google.genai.types"] = genai.types

EM_DASH = "\u2014"
EN_DASH = "\u2013"
LDQUO, RDQUO = "\u201c", "\u201d"
LSQUO, RSQUO = "\u2018", "\u2019"
ELLIPSIS = "\u2026"
NBSP = "\u00a0"
CHINESE = "\u8fc7\u5ea6\u62df\u5408"


def test_clean_markdown_text_preserves_code_wikilinks_and_cjk():
    from sweep_non_ascii import clean_markdown_text

    raw = (
        f"Prose {EM_DASH} with {LDQUO}quotes{RDQUO}{ELLIPSIS} and `{EM_DASH}` span.\n"
        f"- Link [[2026-04-27 {EM_DASH} Keep Link]] and {CHINESE}{EM_DASH}{NBSP}line.\n"
        f"```python\nx = '{EM_DASH}'\n```\n"
    )
    cleaned = clean_markdown_text(raw)
    assert f"Prose - with \"quotes\"... and `{EM_DASH}` span.\n" in cleaned
    assert f"[[2026-04-27 {EM_DASH} Keep Link]]" in cleaned
    assert f"{CHINESE}{EM_DASH} line.\n" in cleaned
    assert f"```python\nx = '{EM_DASH}'\n```\n" in cleaned


def test_research_write_note_passes_validator_hook(tmp_path, monkeypatch):
    import check_notes
    from research.lib import vault as research_vault

    monkeypatch.setattr(research_vault, "VAULT_PATH", tmp_path)

    body = (
        "## For future agent\n"
        f"Summary {EM_DASH} with {LDQUO}quoted{RDQUO} claims{ELLIPSIS} and 2020{EN_DASH}2026{NBSP}span.\n\n"
        f"- Reference [[2026-04-27 {EM_DASH} Keep Link]] stays intact.\n"
        f"- {CHINESE}{EM_DASH}{LDQUO}{CHINESE}{RDQUO}{NBSP}tail.\n"
    )
    saved = research_vault.write_note(
        "research",
        "NIST Framework",
        {
            "date": "2026-12-05",
            "type": "research",
            "tags": ["research"],
            "ai-first": True,
        },
        body,
    )

    assert check_notes.hook_issues(tmp_path, saved) == []
    written = saved.read_text(encoding="utf-8")
    assert f"[[2026-04-27 {EM_DASH} Keep Link]]" in written
    assert f"{CHINESE}{EM_DASH}{LDQUO}{CHINESE}{RDQUO} tail." in written


def test_notebooklm_save_note_passes_validator_hook(tmp_path, monkeypatch):
    _ensure_genai_stub()
    import check_notes
    from research import notebooklm

    monkeypatch.setattr(notebooklm, "NOTEBOOKLM_DIR", tmp_path / "Research" / "NotebookLM")

    saved = notebooklm.save_note(
        topic="Test Topic",
        slug="test-topic",
        today="2026-12-05",
        used_model="gemini-2.5-flash",
        hits=[{"path": "Projects/The Steer.md"}],
        response_text=f"Grounded claim {EM_DASH} {LSQUO}verified{RSQUO} [Projects/The Steer.md].",
    )

    assert check_notes.hook_issues(tmp_path, saved) == []
