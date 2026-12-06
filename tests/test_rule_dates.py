"""scripts/rule_dates.py: which dated _CLAUDE.md rules are due for a keep-or-drop check."""

from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "rule_dates.py"
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import rule_dates  # noqa: E402

TODAY = dt.date(2026, 12, 6)

MANUAL = """\
# Manual

## Auto-Save Rules
- Save decisions right away
- Use full names (added 2026-01-10)

## Corrections

> Example: `- Use the legal name (added 2026-01-15)`

- Invoices go out on the 20th (added 2026-02-01)
- Call Ben, not Ana (added 2026-01-01, checked 2026-11-20)
- Never post as me
* Old style rule (2026-03-03)
1. Numbered rule (added 2026-11-01)

```
- inside a fence (added 2020-01-01)
```
"""


def texts(rows):
    return [r["text"] for r in rows]


def test_old_rules_are_due_oldest_first():
    report = rule_dates.scan(MANUAL, TODAY, 90)
    assert texts(report["due"]) == [
        "Use full names (added 2026-01-10)",
        "Invoices go out on the 20th (added 2026-02-01)",
        "Old style rule (2026-03-03)",
    ]


def test_a_checked_stamp_resets_the_age():
    report = rule_dates.scan(MANUAL, TODAY, 90)
    assert "Call Ben, not Ana (added 2026-01-01, checked 2026-11-20)" not in texts(report["due"])
    assert report["fresh"] == 2


def test_undated_lines_are_listed_only_in_the_corrections_section():
    report = rule_dates.scan(MANUAL, TODAY, 90)
    assert texts(report["undated_corrections"]) == ["Never post as me"]
    assert report["undated_other"] == 1


def test_fences_and_blockquotes_are_not_rules():
    report = rule_dates.scan(MANUAL, TODAY, 90)
    every = texts(report["due"]) + texts(report["undated_corrections"])
    assert not any("inside a fence" in t for t in every)
    assert not any("legal name" in t for t in every)
    assert report["rules_dated"] == 5


def test_due_rows_carry_line_section_date_and_age():
    first = rule_dates.scan(MANUAL, TODAY, 90)["due"][0]
    assert first == {"line": 5, "section": "Auto-Save Rules",
                     "text": "Use full names (added 2026-01-10)",
                     "date": "2026-01-10", "age_days": 330}


def test_the_days_window_moves_the_line():
    assert rule_dates.scan(MANUAL, TODAY, 400)["due"] == []


def test_a_bare_date_mid_line_is_not_a_stamp():
    assert rule_dates.stamp("Moved (2026-03-01) to the new office") is None
    assert rule_dates.stamp("Moved to the new office (2026-03-01)") == dt.date(2026, 3, 1)


def test_an_impossible_date_is_ignored():
    assert rule_dates.stamp("Rule (added 2026-13-45)") is None


def test_corrections_section_presence_is_reported():
    assert rule_dates.scan(MANUAL, TODAY, 90)["has_corrections_section"] is True
    assert rule_dates.scan("## Rules\n- a\n", TODAY, 90)["has_corrections_section"] is False


def test_cli_reads_the_manual_from_a_vault_folder(tmp_path):
    (tmp_path / "_CLAUDE.md").write_text(MANUAL, encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--path", str(tmp_path), "--today", "2026-12-06"],
        capture_output=True, text=True, encoding="utf-8", check=True,
    )
    report = json.loads(proc.stdout)
    assert report["missing"] is False
    assert len(report["due"]) == 3


def test_cli_on_a_vault_with_no_manual_says_missing(tmp_path):
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--path", str(tmp_path)],
        capture_output=True, text=True, encoding="utf-8", check=True,
    )
    assert json.loads(proc.stdout)["missing"] is True
