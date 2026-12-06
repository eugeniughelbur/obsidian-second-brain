"""The wrong-answer log: scripts/corrections.py and the eval's "ignore" field.

Each correction is one entry in one vault note and doubles as a retrieval test
case. These tests pin the parts an agent relies on: the note is created
AI-first, entries round-trip, a gold note that does not exist is refused,
duplicates are not added twice, notes corrected twice are reported, and the
exported cases make retrieval_eval skip the log itself.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "corrections.py"
sys.path.insert(0, str(REPO_ROOT / "scripts"))
sys.path.insert(0, str(REPO_ROOT / "scripts" / "eval"))
sys.path.insert(0, str(REPO_ROOT / "integrations" / "obsidian-mcp-server"))

import corrections  # noqa: E402
import retrieval_eval as rev  # noqa: E402

GOLD = "wiki/projects/Client invoicing.md"
LOG = "wiki/concepts/Corrections Log.md"


def run(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True, text=True, encoding="utf-8",
    )
    if check:
        assert proc.returncode == 0, proc.stderr
    return proc


@pytest.fixture()
def vault(tmp_path: Path) -> Path:
    v = tmp_path / "vault"
    (v / "wiki" / "projects").mkdir(parents=True)
    (v / GOLD).write_text(
        "---\ntype: project\n---\n# Client invoicing\nInvoices are due on the 20th.\n",
        encoding="utf-8",
    )
    return v


def add(vault: Path, question: str = "When is the client invoice due?",
        right: str = "The 20th of each month", today: str = "2026-12-06",
        gold: str = GOLD, check: bool = True) -> subprocess.CompletedProcess:
    return run("add", "--vault", str(vault), "--question", question,
               "--wrong", "The 15th", "--right", right, "--cause", "note-wrong",
               "--gold", gold, "--today", today, check=check)


def test_first_add_creates_an_ai_first_note(vault):
    out = json.loads(add(vault).stdout)
    assert out["added"] is True
    text = (vault / LOG).read_text(encoding="utf-8")
    assert text.startswith("---\n")
    assert "type: corrections-log" in text
    assert "ai-first: true" in text
    assert "## For future agent" in text
    assert "entries: 1" in text


def test_entries_round_trip_through_the_parser(vault):
    add(vault)
    entries = corrections.parse((vault / LOG).read_text(encoding="utf-8"))
    assert len(entries) == 1
    e = entries[0]
    assert e["date"] == "2026-12-06"
    assert e["question"] == "When is the client invoice due?"
    assert e["right"] == "The 20th of each month"
    assert e["cause"] == "note-wrong"
    assert e["gold"] == GOLD
    assert e["fixed-in"] == "[[wiki/projects/Client invoicing]]"


def test_a_missing_gold_note_is_refused_and_nothing_is_written(vault):
    proc = add(vault, gold="wiki/projects/Nope.md", check=False)
    assert proc.returncode == 2
    assert "not found" in proc.stderr
    assert not (vault / LOG).exists()


def test_a_gold_path_outside_the_vault_is_refused(vault, tmp_path):
    (tmp_path / "outside.md").write_text("x", encoding="utf-8")
    proc = add(vault, gold="../outside.md", check=False)
    assert proc.returncode != 0
    assert "outside the vault" in proc.stderr


def test_the_same_correction_is_not_added_twice(vault):
    add(vault)
    out = json.loads(add(vault, today="2026-12-07").stdout)
    assert out["added"] is False
    assert out["reason"] == "duplicate"
    assert len(corrections.parse((vault / LOG).read_text(encoding="utf-8"))) == 1


def test_frontmatter_count_and_updated_follow_each_add(vault):
    add(vault)
    add(vault, question="Who sends the invoice?", right="Ben", today="2026-12-08")
    text = (vault / LOG).read_text(encoding="utf-8")
    assert "entries: 2" in text
    assert "updated: 2026-12-08" in text
    assert "date: 2026-12-06" in text


def test_a_note_corrected_twice_is_a_repeat(vault):
    add(vault)
    add(vault, question="Who sends the invoice?", right="Ben", today="2026-12-08")
    report = json.loads(run("list", "--vault", str(vault)).stdout)
    assert report["count"] == 2
    assert report["repeats"] == [{
        "gold": GOLD, "count": 2, "dates": ["2026-12-06", "2026-12-08"],
        "titles": ["When is the client invoice due?", "Who sends the invoice?"],
    }]


def test_one_correction_is_not_a_repeat(vault):
    add(vault)
    report = json.loads(run("list", "--vault", str(vault)).stdout)
    assert report["repeats"] == []


def test_list_on_a_vault_with_no_log_is_empty_not_an_error(vault):
    report = json.loads(run("list", "--vault", str(vault)).stdout)
    assert report["exists"] is False
    assert report["count"] == 0


def test_entries_land_inside_the_entries_section(vault):
    add(vault)
    log = vault / LOG
    log.write_text(log.read_text(encoding="utf-8") + "\n## Notes\n\nOwner note.\n",
                   encoding="utf-8")
    add(vault, question="Who sends the invoice?", right="Ben", today="2026-12-08")
    text = log.read_text(encoding="utf-8")
    assert text.index("Who sends the invoice?") < text.index("## Notes")
    assert text.rstrip().endswith("Owner note.")


def test_obsidian_style_vault_logs_under_knowledge(tmp_path):
    v = tmp_path / "vault"
    (v / "Knowledge").mkdir(parents=True)
    (v / "Projects").mkdir()
    (v / "Projects" / "Billing.md").write_text("Due the 20th.\n", encoding="utf-8")
    add(v, gold="Projects/Billing.md")
    assert (v / "Knowledge" / "Corrections Log.md").is_file()


def test_cases_carry_the_gold_note_and_ignore_the_log(vault):
    add(vault)
    proc = run("cases", "--vault", str(vault))
    cases = [json.loads(line) for line in proc.stdout.splitlines()]
    assert cases == [{
        "q": "When is the client invoice due?", "gold": [GOLD],
        "title": "Client invoicing", "ignore": [LOG], "source": "correction",
        "date": "2026-12-06",
    }]


def test_cases_skip_an_entry_whose_gold_note_was_removed(vault):
    add(vault)
    (vault / GOLD).unlink()
    proc = run("cases", "--vault", str(vault))
    assert proc.stdout == ""
    assert "skipped 1" in proc.stderr


def test_retrieval_eval_drops_ignored_paths_before_ranking():
    results = [{"path": LOG}, {"path": GOLD}]
    case = {"q": "When is the client invoice due?", "gold": [GOLD]}
    ranked, _ = rev._score_cases([{**case, "ignore": [LOG]}], lambda q: list(results))
    assert ranked[0]["rank"] == 1
    assert ranked[0]["top_hit"] == GOLD


def test_retrieval_eval_without_ignore_keeps_every_result():
    """Guard: a case with no "ignore" is scored exactly as before."""
    results = [{"path": LOG}, {"path": GOLD}]
    ranked, _ = rev._score_cases([{"q": "q", "gold": [GOLD]}], lambda q: list(results))
    assert ranked[0]["rank"] == 2
    assert ranked[0]["top_hit"] == LOG
