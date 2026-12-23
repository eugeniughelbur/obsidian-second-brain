"""`/obsidian-reconcile --report-only` finds contradictions and writes nothing.

The command is prose an agent follows, so these are prose contracts: a copy edit
that lets the mode write to the vault again, or hides it from a reader, fails here.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMMAND = (ROOT / "commands" / "obsidian-reconcile.md").read_text(encoding="utf-8")


def _mode_section() -> str:
    start = COMMAND.index("**Report-only mode.**")
    return COMMAND[start:COMMAND.index("\n1. Read `_CLAUDE.md`", start)]


def test_mode_is_defined_before_the_first_step():
    """An agent works top to bottom. The rule must come before any step that writes."""
    assert COMMAND.index("**Report-only mode.**") < COMMAND.index("vault_checkpoint.py")


def test_mode_names_every_step_it_skips():
    section = _mode_section()
    assert "Skip 2b, 5, 6 and 6b" in section
    for write in ("checkpoint", "rewrite", "conflict note", "`index.md`", "operation-log", "daily note"):
        assert f"no {write}" in section, f"report-only must rule out: {write}"


def test_every_writing_step_repeats_the_exclusion():
    """Each step that writes says so itself, in case the section above is far behind."""
    writing_steps = [line for line in COMMAND.splitlines() if re.match(r"(2b|5|6|6b)\. ", line)]
    assert len(writing_steps) == 4
    for line in writing_steps:
        assert "not in report-only mode" in line, line[:80]


def test_subagents_are_told_not_to_write():
    assert "Tell every subagent the same" in _mode_section()


def test_other_dry_run_spellings_select_the_mode():
    """Read as a topic, `--preview` (the /obsidian-ingest flag) would start a run that rewrites."""
    section = _mode_section()
    assert "`--preview`" in section and "`--dry-run`" in section


def test_mode_beats_a_vault_rule_that_logs_every_run():
    """Bootstrapped vaults tell the agent to log each operation in `_CLAUDE.md`."""
    assert "beats any standing rule in `_CLAUDE.md`" in _mode_section()


def test_mode_is_opt_in():
    assert "Without one of these, it is a normal run" in _mode_section()


def test_guard_a_plain_run_still_resolves():
    """Guard, true before the mode existed too: the default run keeps rewriting."""
    assert "**Clear winner**: rewrite the outdated page" in COMMAND


def test_quote_check_still_runs_and_the_report_admits_its_limit():
    assert "Run steps 1, 2, 3 and 4" in _mode_section()
    assert "It does not prove that the two claims conflict" in COMMAND


def test_mode_is_documented_where_users_look():
    for name in ("README.md", "SKILL.md"):
        assert "--report-only" in (ROOT / name).read_text(encoding="utf-8"), name
