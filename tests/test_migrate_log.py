"""Data-safety tests for the log.md -> Logs/ migration.

migrate_log.py splits a monolithic log.md into per-day files and then replaces
log.md with a pointer. The dangerous interaction is the skip path: a date whose
target already exists is NOT written anywhere, so log.md still holds the only
copy of that section. Replacing log.md unconditionally destroyed it, silently,
with exit code 0 and a success message.

A second way to lose the only copy was the header line. SKILL.md's log.md format,
`## [YYYY-MM-DD] action | Description`, puts the entry on that line, and the split
dropped everything after the date.

A third was the preamble: text above the first dated header belongs to no day,
and the split never read it. Old /obsidian-init started every log.md with one.

Guards: the pointer write is gated on a fully clean migration, the pointer
carries today's date rather than the newest legacy date, every write goes
through note_io.write_exact, an entry on a header line reaches its day's file,
and a preamble is kept in the pointer.
"""

from __future__ import annotations

import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

TWO_DAY_LOG = """---
type: log
---

# Vault Operation Log

## [2026-01-01] init | first entry
- created the vault

## [2026-01-02] save | second entry
- UNIQUE-SENTINEL-SECOND-DAY
"""


def _run(vault: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "scripts/migrate_log.py", "--vault", str(vault), *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )


def _vault(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    vault.mkdir(parents=True)
    (vault / "log.md").write_text(TWO_DAY_LOG, encoding="utf-8")
    return vault


def test_clean_migration_splits_and_replaces_pointer(tmp_path: Path) -> None:
    vault = _vault(tmp_path)

    result = _run(vault)

    assert result.returncode == 0, result.stderr
    assert (vault / "Logs" / "2026-01-01.md").is_file()
    assert "UNIQUE-SENTINEL-SECOND-DAY" in (vault / "Logs" / "2026-01-02.md").read_text()
    assert "Do not write entries into this file." in (vault / "log.md").read_text()


def test_collision_leaves_log_intact_and_exits_nonzero(tmp_path: Path) -> None:
    """The regression this file exists for: a pre-existing target must not cost data."""
    vault = _vault(tmp_path)
    (vault / "Logs").mkdir()
    (vault / "Logs" / "2026-01-02.md").write_text("pre-existing, unrelated\n", encoding="utf-8")

    result = _run(vault)

    assert result.returncode == 1, "a skipped section must fail the run, not report success"

    # The skipped day's content must still exist somewhere in the vault.
    surviving = "\n".join(p.read_text(encoding="utf-8") for p in vault.rglob("*.md"))
    assert "UNIQUE-SENTINEL-SECOND-DAY" in surviving, "skipped section was destroyed"

    # Specifically, log.md must be byte-identical to what we started with.
    assert (vault / "log.md").read_text(encoding="utf-8") == TWO_DAY_LOG
    assert "left intact" in result.stdout


def test_pointer_names_today_not_the_newest_legacy_date(tmp_path: Path) -> None:
    vault = _vault(tmp_path)

    _run(vault)

    pointer = (vault / "log.md").read_text(encoding="utf-8")
    assert f"Logs/{date.today().isoformat()}.md" in pointer
    assert "Logs/2026-01-02.md" not in pointer, "pointer sent future writes to a stale day"


def test_dry_run_writes_nothing(tmp_path: Path) -> None:
    vault = _vault(tmp_path)

    result = _run(vault, "--dry-run")

    assert result.returncode == 0, result.stderr
    assert (vault / "log.md").read_text(encoding="utf-8") == TWO_DAY_LOG
    assert not (vault / "Logs").exists()


def _entries(vault: Path, day: str) -> str:
    """The migrated part of a per-day file: everything after the preamble line."""
    text = (vault / "Logs" / f"{day}.md").read_text(encoding="utf-8")
    return text.split("Append-only.\n\n", 1)[1]


def test_entries_on_the_header_line_are_carried_over_verbatim(tmp_path: Path) -> None:
    """One-line entries are what the commands, the MCP server and the research
    toolkit append to log.md. Each must reach its day's file, in order."""
    vault = _vault(tmp_path)
    (vault / "log.md").write_text(
        "# Vault Operation Log\n"
        "\n"
        "## [2026-01-01] health | 2 critical, 5 warnings, 9 info\n"
        "## [2026-01-01] merge | Ideas/Foo.md -> Ideas/Bar.md\n"
        "\n"
        "## [2026-01-02T09:30] agenda | today - 4 events, 1 conflicts\n"
        "\n"
        "## [2026-01-03] save | Call with the design team\n"
        "- Created Meetings/2026-01-03 - Design.md\n",
        encoding="utf-8",
    )

    result = _run(vault)

    assert result.returncode == 0, result.stderr
    assert _entries(vault, "2026-01-01") == (
        "## [2026-01-01] health | 2 critical, 5 warnings, 9 info\n"
        "\n"
        "## [2026-01-01] merge | Ideas/Foo.md -> Ideas/Bar.md\n"
    )
    assert _entries(vault, "2026-01-02") == (
        "## [2026-01-02T09:30] agenda | today - 4 events, 1 conflicts\n"
    )
    assert _entries(vault, "2026-01-03") == (
        "## [2026-01-03] save | Call with the design team\n"
        "- Created Meetings/2026-01-03 - Design.md\n"
    )


def test_a_header_with_only_a_date_is_not_copied(tmp_path: Path) -> None:
    """A bare date holds no entry, and the per-day file already states the date."""
    vault = _vault(tmp_path)
    (vault / "log.md").write_text(
        "## 2026-01-01\n- created the vault\n\n## [2026-01-02]\n\n## 2026-01-03 \n- saved\n",
        encoding="utf-8",
    )

    result = _run(vault)

    assert result.returncode == 0, result.stderr
    assert _entries(vault, "2026-01-01") == "- created the vault\n"
    assert not (vault / "Logs" / "2026-01-02.md").exists()
    assert _entries(vault, "2026-01-03") == "- saved\n"


@pytest.mark.parametrize("example", [
    "```markdown\n## Template\n```",
    "~~~markdown\n## Template\n~~~",
    "```\n## [1999-01-01]\nexample line\n```",
    "  ~~~~markdown\n~~~\n```\n~~~~ text\n## 1999-01-01\nexample line\n  ~~~~~  ",
])
def test_fenced_headings_stay_in_the_original_day(tmp_path: Path, example: str) -> None:
    vault = _vault(tmp_path)
    first = f"real start\n{example}\nKEEP-ME\n"
    (vault / "log.md").write_text(
        f"# Log\n\n## [2026-12-01]\n\n{first}"
        "## [2026-12-02]\nother day\n## Template\nexample only\n",
        encoding="utf-8",
    )

    result = _run(vault)

    assert result.returncode == 0, result.stderr
    assert sorted(p.name for p in (vault / "Logs").glob("*.md")) == [
        "2026-12-01.md", "2026-12-02.md",
    ]
    assert _entries(vault, "2026-12-01") == first
    assert _entries(vault, "2026-12-02") == "other day\n"


PRESERVED = (
    "## Preserved from the old log.md\n\n"
    "> Kept verbatim from log.md before the split. The instructions above replace any it gives.\n\n"
)


@pytest.mark.parametrize(
    "example",
    [
        "Before the example.\n```markdown\n## Template\n```",
        "  ~~~text\n## [1999-01-01] sample\n  ~~~~",
        "   ````\n```\n~~~~\n````text\n## Template\n   `````",
    ],
)
def test_fenced_headers_and_following_text_stay_in_their_day(tmp_path: Path, example: str) -> None:
    vault = _vault(tmp_path)
    body = f"{example}\nKeep this entry.\n"
    (vault / "log.md").write_text(
        f"## [2026-01-01]\n\n{body}##\u00a02026-01-02\nNext day.\n## Template\nPlaceholder.\n",
        encoding="utf-8",
    )

    assert _run(vault).returncode == 0
    assert _entries(vault, "2026-01-01") == body
    assert _entries(vault, "2026-01-02") == "Next day.\n"
    assert not (vault / "Logs" / "1999-01-01.md").exists()


def test_fenced_date_in_the_preamble_survives_a_rerun(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    log = vault / "log.md"
    example = "Example:\n```md\n## 1999-01-01\n```\nKeep this too.\n"
    log.write_text(f"# Log\n{example}\n## 2026-01-01\nOne.\n", encoding="utf-8")

    assert _run(vault).returncode == 0
    pointer = log.read_text(encoding="utf-8")
    assert pointer.endswith(PRESERVED + example)
    log.write_text(pointer + "\n## 2026-01-02\nTwo.\n", encoding="utf-8")
    assert _run(vault).returncode == 0
    assert log.read_text(encoding="utf-8") == pointer
    assert not (vault / "Logs" / "1999-01-01.md").exists()


@pytest.mark.parametrize(
    "opening",
    ["```\ncut off", "```markdown\n```python\nx = 1\n```\n```", "- item\n    ```\n    code\n```"],
    ids=["never closed", "nested", "opener indented as code"],
)
def test_days_after_a_fence_that_never_closes_keep_their_own_files(
    tmp_path: Path, opening: str
) -> None:
    vault = _vault(tmp_path)
    (vault / "log.md").write_text(
        f"## [2026-01-01]\n{opening}\n## Template\nKeep this.\n"
        "## [2026-01-02]\nTwo.\n## [2026-01-03]\nThree.\n",
        encoding="utf-8",
    )

    assert _run(vault).returncode == 0
    assert _entries(vault, "2026-01-01") == f"{opening}\n## Template\nKeep this.\n"
    assert _entries(vault, "2026-01-02") == "Two.\n"
    assert _entries(vault, "2026-01-03") == "Three.\n"


def test_an_open_fence_above_the_first_day_does_not_stop_the_migration(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    log = vault / "log.md"
    log.write_text("# Log\n```\nOld note.\n\n## [2026-01-01]\nOne.\n", encoding="utf-8")

    assert _run(vault).returncode == 0
    assert log.read_text(encoding="utf-8").endswith(PRESERVED + "```\nOld note.\n")
    assert _entries(vault, "2026-01-01") == "One.\n"


def test_only_fenced_dates_leave_the_log_untouched(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    log = vault / "log.md"
    original = "~~~md\n## [1999-01-01] example\n~~~\n"
    log.write_text(original, encoding="utf-8")

    for args in (("--dry-run",), ()):
        result = _run(vault, *args)
        assert result.returncode == 1
        assert "nothing to migrate" in result.stderr
        assert log.read_text(encoding="utf-8") == original
        assert not (vault / "Logs").exists()


def test_text_above_the_first_dated_header_is_kept_in_the_pointer(tmp_path: Path) -> None:
    """The issue's reproduction: the undated note was in neither output file."""
    plain = _vault(tmp_path / "plain")
    assert _run(plain).returncode == 0
    vault = _vault(tmp_path)
    (vault / "log.md").write_text(
        "---\ntype: log\n---\n# Log\n\nUndated note: moved backups to the NAS.\n\n"
        "## [2026-01-05] save | Saved one note\n",
        encoding="utf-8",
    )

    result = _run(vault)

    assert result.returncode == 0, result.stderr
    # Old frontmatter and title are dropped; only the note is appended.
    assert (vault / "log.md").read_text(encoding="utf-8") == (
        (plain / "log.md").read_text(encoding="utf-8")
        + f"\n{PRESERVED}Undated note: moved backups to the NAS.\n"
    )
    assert "Preserved from the old log.md" in result.stdout
    assert "moved backups" not in (vault / "Logs" / "2026-01-05.md").read_text(encoding="utf-8")


def test_frontmatter_and_title_alone_add_nothing_to_the_pointer(tmp_path: Path) -> None:
    vault = _vault(tmp_path)

    result = _run(vault)

    assert result.returncode == 0, result.stderr
    assert "Preserved" not in (vault / "log.md").read_text(encoding="utf-8")
    assert "Preserved" not in result.stdout


def test_an_old_init_header_is_carried_not_refused(tmp_path: Path) -> None:
    """Pre-v0.9 /obsidian-init wrote a format header and a `## For future Claude` block."""
    vault = _vault(tmp_path)
    preamble = (
        "Chronological record of vault operations.\n"
        "Format: `## [YYYY-MM-DD] action | Description`\n"
        "\n"
        "## For future Claude\n"
        "\n"
        "Append one entry per ingest, save or health check. Never rewrite old entries.\n"
    )
    (vault / "log.md").write_text(
        "---\ntype: log\nai-first: true\n---\n\n# Vault Log\n\n"
        + preamble
        + "\n## [2026-01-01] init | Vault initialized with _CLAUDE.md, index.md, log.md\n",
        encoding="utf-8",
    )

    result = _run(vault)

    assert result.returncode == 0, result.stderr
    pointer = (vault / "log.md").read_text(encoding="utf-8")
    assert pointer.endswith(f"\n{PRESERVED}{preamble}")
    assert _entries(vault, "2026-01-01").startswith("## [2026-01-01] init |")


def test_a_fenced_date_in_the_preamble_stays_in_the_pointer(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    preamble = "Example:\n```markdown\n## [1999-01-01]\n```\nUndated note.\n"
    (vault / "log.md").write_text(
        f"# Log\n\n{preamble}\n## [2026-12-01]\nreal entry\n", encoding="utf-8"
    )

    result = _run(vault)

    assert result.returncode == 0, result.stderr
    assert (vault / "log.md").read_text(encoding="utf-8").endswith(f"{PRESERVED}{preamble}")
    assert not (vault / "Logs" / "1999-01-01.md").exists()
    assert _entries(vault, "2026-12-01") == "real entry\n"


def test_a_fenced_block_not_on_line_one_is_user_text(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    (vault / "log.md").write_text(
        "\n---\nMoved backups to the NAS.\n---\n\n## [2026-01-05] save | one\n", encoding="utf-8"
    )

    assert _run(vault).returncode == 0
    pointer = (vault / "log.md").read_text(encoding="utf-8")
    assert pointer.endswith(f"{PRESERVED}---\nMoved backups to the NAS.\n---\n")


def test_dry_run_with_a_preamble_writes_nothing(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    log = "Undated note.\n\n## [2026-01-05] save | one\n"
    (vault / "log.md").write_text(log, encoding="utf-8")

    result = _run(vault, "--dry-run")

    assert result.returncode == 0, result.stderr
    assert "would keep" in result.stdout
    assert (vault / "log.md").read_text(encoding="utf-8") == log
    assert not (vault / "Logs").exists()


def test_a_second_run_leaves_the_preserved_text_alone(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    (vault / "log.md").write_text(
        "Undated note: moved backups to the NAS.\n\n## [2026-01-05] save | one\n",
        encoding="utf-8",
    )
    assert _run(vault).returncode == 0
    pointer = (vault / "log.md").read_text(encoding="utf-8")
    day = (vault / "Logs" / "2026-01-05.md").read_text(encoding="utf-8")

    result = _run(vault)

    assert result.returncode == 1
    assert "nothing to migrate" in result.stderr
    assert (vault / "log.md").read_text(encoding="utf-8") == pointer
    assert (vault / "Logs" / "2026-01-05.md").read_text(encoding="utf-8") == day


def test_a_rerun_after_new_entries_does_not_nest_the_pointer(tmp_path: Path) -> None:
    """SKILL.md still tells agents to append dated entries to log.md, below the pointer."""
    for preamble in ("Undated note: moved backups to the NAS.\n\n", ""):
        vault = _vault(tmp_path / str(len(preamble)))
        (vault / "log.md").write_text(preamble + "## [2026-01-05] save | one\n", encoding="utf-8")
        assert _run(vault).returncode == 0
        pointer = (vault / "log.md").read_text(encoding="utf-8")
        (vault / "log.md").write_text(pointer + "\n## [2026-02-01] save | two\n", encoding="utf-8")

        result = _run(vault)

        assert result.returncode == 0, result.stderr
        assert (vault / "log.md").read_text(encoding="utf-8") == pointer
        assert _entries(vault, "2026-02-01") == "## [2026-02-01] save | two\n"


def test_an_edited_pointer_is_still_not_nested(tmp_path: Path) -> None:
    """Found by `type: log-index`, not its exact text: a reformat must not nest it (#472 review)."""
    for preamble in ("Undated note: moved backups to the NAS.\n\n", ""):
        vault = _vault(tmp_path / str(len(preamble)))
        (vault / "log.md").write_text(preamble + "## [2026-01-05] save | one\n", encoding="utf-8")
        assert _run(vault).returncode == 0
        pointer = (vault / "log.md").read_text(encoding="utf-8")
        edited = pointer.replace(
            'description: "Pointer to per-day vault operation logs under Logs/"',
            "description: Pointer to per-day vault operation logs under Logs/",
        )
        assert edited != pointer
        (vault / "log.md").write_text(edited + "\n## [2026-02-01] save | two\n", encoding="utf-8")

        result = _run(vault)

        assert result.returncode == 0, result.stderr
        assert (vault / "log.md").read_text(encoding="utf-8") == pointer
        assert pointer.count("Do not write entries into this file") == 1
        assert _entries(vault, "2026-02-01") == "## [2026-02-01] save | two\n"


def test_a_rerun_in_a_lowercase_logs_vault_does_not_nest_the_pointer(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    (vault / "logs").mkdir()
    (vault / "log.md").write_text("## [2026-01-05] save | one\n", encoding="utf-8")
    assert _run(vault).returncode == 0
    pointer = (vault / "log.md").read_text(encoding="utf-8")
    assert "`logs/" in pointer
    (vault / "log.md").write_text(pointer + "\n## [2026-02-01] save | two\n", encoding="utf-8")

    result = _run(vault)

    assert result.returncode == 0, result.stderr
    assert (vault / "log.md").read_text(encoding="utf-8") == pointer
    assert "Preserved" not in pointer


def test_log_index_outside_the_frontmatter_is_user_text(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    (vault / "log.md").write_text(
        "---\ntype: log\n---\n\ntype: log-index is what the new pointer will say.\n\n"
        "## [2026-01-05] save | one\n",
        encoding="utf-8",
    )
    assert _run(vault).returncode == 0
    assert "type: log-index is what the new pointer will say." in (
        vault / "log.md").read_text(encoding="utf-8")
