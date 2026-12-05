"""Check 8 of `hooks/validate-ai-first.sh` validates `status:` enums on core
status-bearing note types so synonyms like `status: paused` do not silently hide
notes from Obsidian Bases views, `/obsidian-projects`, or `/obsidian-health`.

The check is opt-in (`AI_FIRST_ENABLE_CHECKS=8`): real vaults carry custom
statuses, so it stays silent until a vault asks for it.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from _bash import BASH

REPO_ROOT = Path(__file__).resolve().parents[1]
HOOK = REPO_ROOT / "hooks/validate-ai-first.sh"


def run(vault: Path, note: Path, **env):
    """Run the hook with Check 8 opted in unless a test passes its own value.
    The config file is pinned to a path that does not exist, so the developer's
    own toolkit .env cannot switch checks on or off under the test."""
    env.setdefault("AI_FIRST_ENABLE_CHECKS", "8")
    env.setdefault("OBSIDIAN_ENV_FILE", str(vault.parent / "no-such.env"))
    return subprocess.run(
        [BASH, str(HOOK)],
        input=json.dumps({"tool_name": "Write", "tool_input": {"file_path": str(note)}}),
        env=dict(os.environ, OBSIDIAN_VAULT_PATH=str(vault), **env),
        capture_output=True,
        text=True,
    )


def message(result) -> str:
    assert result.returncode == 0, result.stderr
    if not result.stdout.strip():
        return ""
    return json.loads(result.stdout)["systemMessage"]


def write_note(vault: Path, name: str, note_type: str, status_line: str) -> Path:
    note = vault / name
    extra = f"{status_line}\n" if status_line else ""
    note.write_text(
        f"---\ndate: 2026-12-05\ntype: {note_type}\n{extra}tags:\n  - {note_type}\nai-first: true\n---\n\n"
        "## For future agent\nSummary.\n",
        encoding="utf-8",
    )
    return note


@pytest.fixture()
def vault(tmp_path):
    v = tmp_path / "vault"
    v.mkdir()
    return v


def test_invalid_project_status_paused_warns_with_allowed_values(vault):
    note = write_note(vault, "Echo5 AI.md", "project", "status: paused")
    msg = message(run(vault, note))
    assert "invalid status 'paused' for type 'project'" in msg
    assert "on-hold" in msg


@pytest.mark.parametrize(
    ("note_type", "statuses"),
    [
        ("project", ["active", "planning", "on-hold", "blocked", "stalled", "idle", "completed", "archived"]),
        ("task", ["in-progress", "open", "waiting", "done", "completed", "cancelled"]),
        ("tool", ["active", "evaluating", "retired"]),
        ("idea", ["captured", "exploring", "graduated", "shelved"]),
        ("adr", ["proposed", "accepted", "superseded"]),
        ("conflict", ["open", "resolved"]),
    ],
)
def test_all_documented_statuses_pass(vault, note_type, statuses):
    for idx, st in enumerate(statuses):
        note = write_note(vault, f"{note_type}-{idx}.md", note_type, f"status: {st}")
        assert message(run(vault, note)) == "", (note_type, st)


def test_quotes_inline_comments_empty_and_templater_values_pass(vault):
    assert message(run(vault, write_note(vault, "a.md", "project", 'status: "on-hold" # paused for now'))) == ""
    assert message(run(vault, write_note(vault, "b.md", "task", "status: 'waiting'"))) == ""
    assert message(run(vault, write_note(vault, "c.md", "project", "status:"))) == ""
    assert message(run(vault, write_note(vault, "d.md", "project", "status: <% tp.frontmatter.status %>"))) == ""
    assert message(run(vault, write_note(vault, "e.md", "project", "nested:\n  status: paused"))) == ""


def test_custom_and_preset_types_are_not_constrained(vault):
    assert message(run(vault, write_note(vault, "lit.md", "literature", ""))) == ""
    assert message(run(vault, write_note(vault, "dbg.md", "debug", "status: investigating"))) == ""
    assert message(run(vault, write_note(vault, "custom.md", "client-engagement", "status: retainer"))) == ""


def test_skip_checks_8_disables_status_check_only(vault):
    note = vault / "bad.md"
    note.write_text(
        "---\ndate: 2026-12-05\ntype: project\nstatus: paused\ntags:\n  - bad tag\nai-first: true\n---\n\n"
        "## For future agent\nSummary.\n",
        encoding="utf-8",
    )
    both = message(run(vault, note))
    assert "invalid status 'paused'" in both
    assert "bad tag" in both

    skipped = message(run(vault, note, AI_FIRST_SKIP_CHECKS="8"))
    assert "invalid status" not in skipped
    assert "bad tag" in skipped


def test_status_check_is_off_by_default(vault):
    note = write_note(vault, "paused.md", "project", "status: paused")
    assert message(run(vault, note, AI_FIRST_ENABLE_CHECKS="")) == ""


def test_status_check_opts_in_from_the_config_file(vault):
    note = write_note(vault, "paused.md", "project", "status: paused")
    env_file = vault.parent / "toolkit.env"
    env_file.write_text("AI_FIRST_ENABLE_CHECKS=8\n", encoding="utf-8")
    msg = message(run(vault, note, AI_FIRST_ENABLE_CHECKS="", OBSIDIAN_ENV_FILE=str(env_file)))
    assert "invalid status 'paused' for type 'project'" in msg


def test_enabling_other_checks_does_not_enable_status_check(vault):
    note = write_note(vault, "paused.md", "project", "status: paused")
    assert message(run(vault, note, AI_FIRST_ENABLE_CHECKS="18,80")) == ""
