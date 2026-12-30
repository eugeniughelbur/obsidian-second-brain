"""Regression tests for lexical title matching (issue #519).

Title scoring uses word-start matching allowing up to 3 trailing non-CJK word
characters so plurals and short inflections match while mid-word and long-suffix
false positives do not hijack rankings or push absent queries over the
no-answer threshold. Body scoring stays substring matching, and CJK bigrams
stay substring matching.
"""

from __future__ import annotations

import importlib
import sys
import unicodedata
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "integrations" / "obsidian-mcp-server"))

NO_ANSWER_THRESHOLD = 9.8


@pytest.fixture()
def vault(tmp_path, monkeypatch):
    v = tmp_path / "vault"
    v.mkdir()
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(v))
    import vault_ops

    importlib.reload(vault_ops)
    return v, vault_ops


def _count(ops, title: str, term: str) -> int:
    return ops._count_title_term(title.lower(), term.lower(), ops._title_term_pattern(term.lower()))


def test_rejects_mid_word_and_long_suffix_title_matches(vault):
    _, ops = vault
    assert _count(ops, "Braintrust", "rust") == 0
    assert _count(ops, "Vercel Agent Browser CLI", "row") == 0
    assert _count(ops, "Tailscale", "tail") == 0
    assert _count(ops, "Multimodal", "multi") == 0
    assert _count(ops, "Agentless", "agent") == 0
    assert _count(ops, "Running", "run") == 0


def test_allows_word_start_and_up_to_three_trailing_word_chars(vault):
    _, ops = vault
    # 0, 1, 2, 3 trailing word chars
    assert _count(ops, "Agent", "agent") == 1
    assert _count(ops, "Agents", "agent") == 1
    assert _count(ops, "Agentic", "agent") == 1
    assert _count(ops, "Agential", "agent") == 1
    assert _count(ops, "Agentless", "agent") == 0

    assert _count(ops, "Skills", "skill") == 1
    assert _count(ops, "Indexed", "index") == 1
    assert _count(ops, "Indexing", "index") == 1
    assert _count(ops, "Boxes", "box") == 1
    # Trailing word chars include digits so versioned tech titles still match
    # (note: short numbered notes like log123/note1 also match up to 3 digits).
    assert _count(ops, "Python3", "python") == 1
    assert _count(ops, "agent123", "agent") == 1
    assert _count(ops, "agent2026", "agent") == 0


def test_non_backslash_b_boundaries_for_cjk_underscore_hyphen_and_latin(vault):
    _, ops = vault
    # CJK characters must not block ASCII word boundaries.
    assert _count(ops, "使用docker部署", "docker") == 1
    assert _count(ops, "使用docker部署docker", "docker") == 2
    assert _count(ops, "エージェントagent設計", "agent") == 1
    assert _count(ops, "도커docker설정", "docker") == 1

    # Underscores and hyphens act as word separators.
    assert _count(ops, "agent_memory", "memory") == 1
    assert _count(ops, "agent_memory", "agent") == 1
    assert _count(ops, "_memory", "memory") == 1
    assert _count(ops, "memory_v2", "memory") == 1
    assert _count(ops, "code-mode", "mode") == 1
    # Direct helper check (note: _query_terms drops tokens with len <= 2).
    assert _count(ops, "oh-my-pi", "pi") == 1

    # Fullwidth and CJK punctuation act as separators.
    assert _count(ops, "（docker）", "docker") == 1
    assert _count(ops, "「agent」", "agent") == 1
    assert _count(ops, "【rust】", "rust") == 1
    assert _count(ops, "docker：部署", "docker") == 1
    assert _count(ops, "agent、memory", "memory") == 1

    # Extra East Asian word ranges (Hangul Jamo NFD, compat Jamo, Bopomofo,
    # Japanese iteration mark, CJK Ext-B) must not block ASCII boundaries.
    assert _count(ops, "\u1100docker\u1161", "docker") == 1
    assert _count(ops, "ㅎdockerㅎ", "docker") == 1
    assert _count(ops, "ㄅdockerㄆ", "docker") == 1
    assert _count(ops, "々agent々", "agent") == 1
    assert _count(ops, "\U00020000docker\U00020001", "docker") == 1

    # Possessives and smart quotes separate base words cleanly.
    assert _count(ops, "agent's", "agent") == 1
    assert _count(ops, "agent\u2019s", "agent") == 1
    assert _count(ops, "agent's", "agents") == 0

    # Underscore-containing query terms keep snake_case matching intact.
    assert _count(ops, "my_agent_memory_v2", "agent_memory") == 1
    assert _count(ops, "xagent_memory", "agent_memory") == 0

    # Accented Latin stays part of a word across NFC and NFD forms.
    assert _count(ops, "café", "café") == 1
    assert _count(ops, "cafés", "café") == 1
    assert _count(ops, "décafé", "café") == 0
    assert _count(ops, unicodedata.normalize("NFD", "décafé"), "cafe") == 0
    assert _count(ops, unicodedata.normalize("NFD", "über"), "ber") == 0
    assert _count(ops, unicodedata.normalize("NFD", "café"), "café") == 1

    # Non-Latin scripts (Cyrillic and Greek) follow the same word-start rule.
    assert _count(ops, "агенты", "агент") == 1
    assert _count(ops, "агентами", "агент") == 1
    assert _count(ops, "агентство", "агент") == 0
    assert _count(ops, "суперагент", "агент") == 0
    assert _count(ops, "αλφας", "αλφα") == 1
    assert _count(ops, "υπεραλφα", "αλφα") == 0


def test_cjk_bigram_title_matching_stays_substring(vault):
    _, ops = vault
    pat = ops._title_term_pattern("知識")
    assert pat is None
    assert ops._count_title_term("知識管理", "知識", pat) == 1
    assert ops._count_title_term("知識管理と知識", "知識", pat) == 2


def test_repeated_title_occurrences_count_distinct_matches(vault):
    _, ops = vault
    assert _count(ops, "agent agents agentic", "agent") == 3
    assert _count(ops, "rust in braintrust and rust", "rust") == 2
    assert _count(ops, "aa aa", "aa") == 2
    assert _count(ops, "aabaa", "aa") == 1
    assert _count(ops, "agentagents", "agent") == 0
    assert _count(ops, "agent", "") == 0
    # Regex metacharacters are escaped literally.
    assert _count(ops, "c++ guide", "c++") == 1
    assert _count(ops, "foo(bar) baz", "foo(bar)") == 1


def test_body_scoring_stays_substring_without_title_boost(vault):
    v, ops = vault
    (v / "Running.md").write_text(
        "---\ntype: note\n---\n\nThe process is running smoothly.\n",
        encoding="utf-8",
    )
    (v / "Braintrust.md").write_text(
        "---\ntype: company\n---\n\nBraintrust builds eval tooling.\n",
        encoding="utf-8",
    )
    (v / "Run Guide.md").write_text(
        "---\ntype: note\n---\n\nA short note.\n",
        encoding="utf-8",
    )

    run_hits = ops.search("run", semantic=False, with_scores=True)
    by_path = {r["path"]: r for r in run_hits}
    assert "Running.md" in by_path  # body substring "running" still matches "run"
    assert "Run Guide.md" in by_path
    # "Run Guide" gets the title boost; "Running" (4 trailing chars) does not.
    assert run_hits[0]["path"] == "Run Guide.md"
    assert by_path["Run Guide.md"]["score"] > by_path["Running.md"]["score"]

    rust_hits = ops.search("rust", semantic=False, with_scores=True)
    assert len(rust_hits) == 1
    assert rust_hits[0]["path"] == "Braintrust.md"
    # Body-only hit (no 5x title boost) stays well below the no-answer threshold.
    assert rust_hits[0]["score"] < NO_ANSWER_THRESHOLD


def test_length_norm_false_branch_uses_title_matcher(vault, monkeypatch):
    v, ops = vault
    monkeypatch.setattr(ops, "_SEARCH_LENGTH_NORM", False)
    (v / "Braintrust.md").write_text(
        "---\ntype: note\n---\n\nEval vendor notes.\n",
        encoding="utf-8",
    )
    (v / "Rust Guide.md").write_text(
        "---\ntype: note\n---\n\nMemory safety notes.\n",
        encoding="utf-8",
    )
    (v / "Agents.md").write_text(
        "---\ntype: note\n---\n\nOverview.\n",
        encoding="utf-8",
    )

    rust_hits = {
        r["path"]: r["score"] for r in ops.search("rust", semantic=False, with_scores=True)
    }
    assert "Braintrust.md" not in rust_hits
    assert rust_hits["Rust Guide.md"] == pytest.approx(5.0, abs=1e-6)

    agent_hits = {
        r["path"]: r["score"] for r in ops.search("agent", semantic=False, with_scores=True)
    }
    assert agent_hits["Agents.md"] == pytest.approx(5.0, abs=1e-6)


def test_absent_queries_do_not_get_entity_boosted_title_hijack(vault):
    v, ops = vault
    (v / "Braintrust.md").write_text(
        "---\ntype: company\n---\n\nBraintrust evaluates LLM applications.\n",
        encoding="utf-8",
    )
    (v / "Tailscale.md").write_text(
        "---\ntype: tool\n---\n\nTailscale is a mesh VPN.\n",
        encoding="utf-8",
    )

    for query in ("rust tokio", "tail latency"):
        hits = ops.search(query, semantic=False, with_scores=True)
        top_score = max((r["score"] for r in hits), default=0.0)
        assert top_score < NO_ANSWER_THRESHOLD, (
            f"{query!r} unexpectedly scored {top_score:.3f} >= {NO_ANSWER_THRESHOLD}"
        )


def test_end_to_end_cjk_and_underscore_titles_rank_first(vault):
    v, ops = vault
    (v / "使用docker部署.md").write_text(
        "---\ntype: note\n---\n\nGuide body.\n",
        encoding="utf-8",
    )
    (v / "agent_memory.md").write_text(
        "---\ntype: note\n---\n\nArchitecture notes.\n",
        encoding="utf-8",
    )
    (v / "unrelated.md").write_text(
        "---\ntype: note\n---\n\ndocker and memory mentioned once.\n",
        encoding="utf-8",
    )

    docker_hits = ops.search("docker", semantic=False)
    assert docker_hits[0]["path"] == "使用docker部署.md"

    memory_hits = ops.search("memory", semantic=False)
    assert memory_hits[0]["path"] == "agent_memory.md"
