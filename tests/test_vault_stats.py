"""vault_stats: a count is only as honest as its denominator.

Pins the four census sins from the stress test (fix 6/24): .git/_export
markdown counted as vault notes (stats doubled after every OKF export),
tab-indented nested YAML keys leaking to top level and flipping type counts,
non-UTF-8 notes silently dropped from every count with no footnote, and the
odd-one-out CLI (--vault only, --path rejected).
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "scripts/vault_stats.py", *args],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def _json_of(result: subprocess.CompletedProcess) -> dict:
    return json.loads(result.stdout[result.stdout.find("{"):])


def test_git_and_export_folders_are_not_counted(tmp_path):
    vault = tmp_path / "vault"
    (vault / ".git").mkdir(parents=True)
    (vault / "_export" / "okf").mkdir(parents=True)
    (vault / "note.md").write_text("---\ntype: concept\n---\nbody\n", encoding="utf-8")
    (vault / ".git" / "junk.md").write_text("---\ntype: junk\n---\n", encoding="utf-8")
    (vault / "_export" / "okf" / "note.md").write_text(
        "---\ntype: concept\n---\nexported copy\n", encoding="utf-8"
    )

    result = _run("--path", str(vault), "--json")
    assert result.returncode == 0, result.stderr
    stats = _json_of(result)
    # One real note; the exported copy and .git junk must not inflate anything.
    assert stats["total_notes"] == 1
    assert stats["by_type"] == {"concept": 1}


def test_tab_indented_nested_keys_do_not_leak(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "proj.md").write_text(
        "---\ntype: project\nstatus: active\nmeta:\n\tstatus: archived\n\ttype: person\n---\nbody\n",
        encoding="utf-8",
    )

    result = _run("--path", str(vault), "--json")
    assert result.returncode == 0, result.stderr
    stats = _json_of(result)
    assert stats["by_type"] == {"project": 1}
    assert stats["projects"]["by_status"] == {"active": 1}


def test_unreadable_notes_are_footnoted_not_hidden(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "good.md").write_text("---\ntype: concept\n---\nbody\n", encoding="utf-8")
    (vault / "bad.md").write_bytes(b"---\ntype: concept\n---\ncaf\xe9\n")

    result = _run("--path", str(vault), "--json")
    assert result.returncode == 0, result.stderr
    assert "skipped unreadable note" in result.stderr and "bad.md" in result.stderr
    stats = _json_of(result)
    assert stats["total_notes"] == 1
    assert stats["skipped_unreadable"] == 1

    # The human-readable block carries the footnote too.
    block = _run("--path", str(vault), "--print-only")
    assert "1 unreadable file(s) skipped" in block.stdout


def test_dot_prefixed_files_are_not_counted(tmp_path):
    """AppleDouble companions (._Note.md on exFAT/SMB) must not inflate stats.

    Twin of vault_health's #290 fix: on a macOS volume with no native extended
    attributes, every file acquires a binary ._<name> sibling that rglob
    matches. vault_health stopped counting them; vault_stats must too."""
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "Note.md").write_text("---\ntype: concept\n---\nbody\n", encoding="utf-8")
    # AppleDouble companion - same name, dot-prefixed
    (vault / "._Note.md").write_text("---\ntype: concept\n---\nbody\n", encoding="utf-8")
    # Dot-prefixed subdirectory
    (vault / ".hidden").mkdir()
    (vault / ".hidden" / "secret.md").write_text("---\ntype: concept\n---\nbody\n", encoding="utf-8")

    result = _run("--path", str(vault), "--json")
    assert result.returncode == 0, result.stderr
    stats = _json_of(result)
    assert stats["total_notes"] == 1
    assert stats["by_type"] == {"concept": 1}


def test_path_flag_matches_sibling_scripts(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "note.md").write_text("---\ntype: concept\n---\nbody\n", encoding="utf-8")

    for flag in ("--path", "--vault"):
        result = _run(flag, str(vault), "--json")
        assert result.returncode == 0, (flag, result.stderr)
        assert _json_of(result)["total_notes"] == 1


def test_entities_block_counts_every_entity_kind(tmp_path):
    """#302: companies and tools have schemas since #286, but the stats only
    counted people. `entities` counts every kind with a by-kind split, and
    `people` keeps its old meaning for the consumers that read it."""
    vault = tmp_path / "vault"
    vault.mkdir()
    for name, ntype in [("Ana", "person"), ("Bo", "person"), ("Acme", "company"),
                        ("Hammer", "tool"), ("Plan", "project")]:
        (vault / f"{name}.md").write_text(f"---\ntype: {ntype}\n---\nbody\n", encoding="utf-8")

    stats = _json_of(_run("--path", str(vault), "--json"))
    assert stats["entities"] == {"total": 4, "by_kind": {"person": 2, "company": 1, "tool": 1}}
    assert stats["people"]["total"] == 2


def test_a_trailing_comment_is_not_part_of_the_value(tmp_path):
    """The schemas in references/ai-first-rules.md and vault-schema.md put a
    `# ...` comment after the value. A note written from them kept the comment in
    its `type` and `status`, so it was counted under a type and a status of its
    own and the person never reached the people count."""
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "proj.md").write_text(
        "---\ntype: project\nstatus: active   # active | planning | completed | archived | on-hold\n---\nbody\n",
        encoding="utf-8",
    )
    (vault / "proj2.md").write_text("---\ntype: project\nstatus: 'active' # done\n---\nbody\n", encoding="utf-8")
    (vault / "ann.md").write_text(
        "---\ntype: person                    # or: company, tool (schemas in references/ai-first-rules.md)\n---\nbody\n",
        encoding="utf-8",
    )
    # A `#` inside the value or inside quotes is part of the value.
    (vault / "tag.md").write_text('---\ntype: idea\nstatus: "c#"\n---\nbody\n', encoding="utf-8")

    result = _run("--path", str(vault), "--json")
    assert result.returncode == 0, result.stderr
    stats = _json_of(result)
    assert stats["by_type"] == {"project": 2, "person": 1, "idea": 1}
    assert stats["projects"]["by_status"] == {"active": 2}
    assert stats["people"]["total"] == 1
    assert stats["ideas"]["by_status"] == {"c#": 1}
