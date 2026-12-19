"""`PINNED.md` is loaded in every session, and nothing noticed when it was not cleared.

`/obsidian-world` lets an agent pin task facts to `PINNED.md` at the vault root,
loads the file at L0, and says to clear it when the task is done. No script,
hook or health check read the file, so the rule had no one watching it. With
several tasks pinning to the one file at once, no session could clear it without
wiping the others' pins, and a file meant for a few facts grew past 60 KB in
days, most of it progress notes.

The check has two findings: over the size budget, and unchanged for longer than
a pin should live. The property worth pinning hardest is the negative one - an
absent file, a small recent one and a cleared one must all stay silent.
All fixtures are synthetic.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, time, timedelta
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import vault_health as vh  # noqa: E402

PIN = "## 2026-01-05 - billing migration\n\n- staging db: `billing_stage`\n- cutover: Friday\n"


@pytest.fixture()
def vault(tmp_path):
    v = tmp_path / "vault"
    v.mkdir()
    return v


def _pin(vault: Path, text: str = PIN, days_old: int = 0) -> Path:
    """Write PINNED.md and date its last change `days_old` days before today."""
    path = vault / vh.PINNED_FILE
    path.write_text(text, encoding="utf-8")
    # Noon, so the day count cannot slip by one at either edge of the day.
    when = datetime.combine(vh.TODAY - timedelta(days=days_old), time(12)).timestamp()
    os.utime(path, (when, when))
    return path


def test_no_pinned_file_is_not_a_defect(vault):
    """Pinning is optional. A vault that never pinned anything sees nothing."""
    assert vh.check_pinned_file(vault) == []


def test_a_small_recent_pin_reports_nothing(vault):
    """The ordinary case: one task in progress, a few facts, written today."""
    _pin(vault)
    assert vh.check_pinned_file(vault) == []


def test_an_oversized_file_is_reported_with_its_size(vault):
    _pin(vault, PIN + "- progress note\n" * 600)
    issues = vh.check_pinned_file(vault)
    assert [i["type"] for i in issues] == ["pinned_file"]
    assert issues[0]["severity"] == "warning"
    assert issues[0]["files"] == ["PINNED.md"]
    assert issues[0]["bytes"] > vh.PINNED_MAX_BYTES
    assert "8 KB budget" in issues[0]["message"], issues[0]["message"]


def test_a_pin_nobody_changed_is_reported_with_its_age(vault):
    """Small, but the task it was written for is over and it is still loaded."""
    _pin(vault, days_old=30)
    issues = vh.check_pinned_file(vault)
    assert [i["type"] for i in issues] == ["pinned_file"]
    assert issues[0]["severity"] == "warning"
    assert issues[0]["days_unchanged"] == 30
    assert "30d" in issues[0]["message"]


def test_size_and_age_are_separate_findings(vault):
    _pin(vault, PIN + "- progress note\n" * 600, days_old=30)
    issues = vh.check_pinned_file(vault)
    assert len(issues) == 2
    assert "bytes" in issues[0] and "days_unchanged" in issues[1]


def test_the_limits_themselves_are_within_budget(vault):
    """A file at exactly the budget, last changed exactly the limit ago, is fine."""
    _pin(vault, "x" * vh.PINNED_MAX_BYTES, days_old=vh.PINNED_STALE_DAYS)
    assert vh.check_pinned_file(vault) == []

    _pin(vault, "x" * (vh.PINNED_MAX_BYTES + 1), days_old=vh.PINNED_STALE_DAYS + 1)
    assert len(vh.check_pinned_file(vault)) == 2


@pytest.mark.parametrize("cleared", [
    "",
    "\n\n",
    "# Pinned\n",
    "---\ntype: pinned\ndate: 2026-01-05\ntags: [pinned]\nai-first: true\n---\n\n# Pinned\n",
])
def test_a_cleared_file_is_quiet_however_old(vault, cleared):
    """Clearing the pins is the instruction. A file left with only its frontmatter
    or a title has been cleared, and must not ring for being old."""
    _pin(vault, cleared, days_old=400)
    assert vh.check_pinned_file(vault) == []


def test_only_the_root_file_is_read(vault):
    """`/obsidian-world` pins to the vault root. A note that happens to share the
    name deeper in the tree is an ordinary note."""
    (vault / "Projects").mkdir()
    nested = vault / "Projects" / vh.PINNED_FILE
    nested.write_text("- progress note\n" * 2000, encoding="utf-8")
    assert vh.check_pinned_file(vault) == []


def test_limits_can_be_changed_per_vault(vault):
    _pin(vault, PIN, days_old=3)
    assert vh.check_pinned_file(vault) == []

    (vault / ".vault-config.json").write_text(
        json.dumps({"pinned_max_bytes": 50, "pinned_stale_days": 2}), encoding="utf-8")
    assert vh.load_pinned_limits(vault) == (50, 2)
    assert len(vh.check_pinned_file(vault)) == 2

    (vault / ".vault-config.json").write_text(
        json.dumps({"pinned_max_bytes": 500_000, "pinned_stale_days": 3650}), encoding="utf-8")
    _pin(vault, PIN + "- progress note\n" * 600, days_old=30)
    assert vh.check_pinned_file(vault) == []


@pytest.mark.parametrize("config", [
    None, "{not json", "[]",
    '{"pinned_max_bytes": "8k", "pinned_stale_days": "a week"}',
    '{"pinned_max_bytes": 0, "pinned_stale_days": -1}',
    '{"pinned_max_bytes": true, "pinned_stale_days": 2.5}',
])
def test_limits_fall_back_to_the_defaults(vault, config):
    """Same contract as the policy keys: only a positive whole number is a limit."""
    if config is not None:
        (vault / ".vault-config.json").write_text(config, encoding="utf-8")
    assert vh.load_pinned_limits(vault) == (vh.PINNED_MAX_BYTES, vh.PINNED_STALE_DAYS)


def test_reported_in_the_health_run(vault):
    _pin(vault, PIN + "- progress note\n" * 600)
    result = vh.run_health_check(vault)
    assert "Pinned file" in result["counts"], (
        "check_pinned_file exists but run_health_check never calls it, so no "
        "user would ever see it"
    )
    assert result["counts"]["Pinned file"] == 1


def test_a_healthy_pin_adds_nothing_to_the_health_run(vault):
    _pin(vault)
    result = vh.run_health_check(vault)
    assert result["counts"]["Pinned file"] == 0
    assert [i for i in result["issues"] if i["type"] == "pinned_file"] == []


# The other half lives in command instructions, not code: these pins fail if an
# edit drops the rule for several tasks pinning at once, or the finding's entry.
@pytest.mark.parametrize("rel, phrases", [
    ("commands/obsidian-world.md", [
        "`## YYYY-MM-DD - task name`",
        "remove that task's block from `PINNED.md`",
        "Pin only the facts needed to resume the task",
    ]),
    ("commands/obsidian-health.md", [
        "**`pinned_file` findings?**",
        "`pinned_max_bytes` and `pinned_stale_days`",
    ]),
])
def test_the_pinning_rules_are_in_the_instructions(rel, phrases):
    text = (REPO_ROOT / rel).read_text(encoding="utf-8")
    missing = [p for p in phrases if p not in text]
    assert not missing, f"{rel} lost its pinning rules: {missing}"
