"""Tests for scripts/vault_checkpoint.py (snapshot and undo for vault-rewriting runs).

Every test builds a throwaway git repo with synthetic notes and drives the real
CLI. The contract under test: snapshots live only on refs/osb/, the user's
HEAD, branch, index and working tree never move, undo restores exactly the files
a run touched and refuses the ones the user edited since, and a vault outside a
git repo never makes a command fail.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "vault_checkpoint.py"
SKIP_MESSAGE = "vault is not a git repo, checkpoints skipped"


def _env(tmp_path: Path, **extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        HOME=str(tmp_path / "home"),
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        OBSIDIAN_ENV_FILE=str(tmp_path / "none.env"),
        PYTHONIOENCODING="utf-8",
    )
    env.update(extra)
    return env


def git(cwd: Path, *args: str, tmp_path: Path, extra_env: dict | None = None) -> str:
    """Run git as a person with an identity (repo setup and inspection only)."""
    env = _env(tmp_path)
    env.update(
        GIT_AUTHOR_NAME="Test",
        GIT_AUTHOR_EMAIL="t@example.com",
        GIT_COMMITTER_NAME="Test",
        GIT_COMMITTER_EMAIL="t@example.com",
    )
    env.update(extra_env or {})
    out = subprocess.run(
        ["git", *args], cwd=cwd, env=env, check=True, capture_output=True
    )
    return out.stdout.decode("utf-8", "replace")


def cp(vault: Path, tmp_path: Path, *args: str, env: dict | None = None, rc: int = 0) -> dict:
    """Run the checkpoint CLI and return its one JSON line."""
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--vault", str(vault), *args],
        cwd=tmp_path,
        env=env or _env(tmp_path),
        capture_output=True,
    )
    assert proc.returncode == rc, proc.stderr.decode("utf-8", "replace")
    lines = proc.stdout.decode("utf-8").strip().splitlines()
    assert len(lines) == 1, lines
    return json.loads(lines[0])


def write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def read(root: Path, rel: str) -> str:
    return (root / rel).read_text(encoding="utf-8")


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    """A committed vault that is its own git repo."""
    (tmp_path / "home").mkdir()
    root = tmp_path / "vault"
    root.mkdir()
    git(root, "init", "-q", tmp_path=tmp_path)
    write(root, "People/Ada.md", "ada v1\n")
    write(root, "Projects/Alpha.md", "alpha v1\n")
    write(root, "Ideas/Seed.md", "seed v1\n")
    write(root, ".obsidian/workspace.json", "{}\n")
    git(root, "add", "-A", tmp_path=tmp_path)
    git(root, "commit", "-qm", "init", tmp_path=tmp_path)
    return root


def simulate_run(root: Path) -> None:
    """What a bad command does: change one note, delete one, add one."""
    write(root, "People/Ada.md", "ada REWRITTEN\n")
    (root / "Projects/Alpha.md").unlink()
    write(root, "Synthesis/New.md", "new page\n")


def test_begin_end_show_list(vault, tmp_path):
    began = cp(vault, tmp_path, "begin", "--label", "obsidian-save")
    cp_id = began["id"]
    assert began["ok"] is True and cp_id
    simulate_run(vault)
    assert cp(vault, tmp_path, "end", cp_id)["ok"] is True

    shown = cp(vault, tmp_path, "show", cp_id)
    assert shown["added"] == ["Synthesis/New.md"]
    assert shown["changed"] == ["People/Ada.md"]
    assert shown["deleted"] == ["Projects/Alpha.md"]
    assert shown["label"] == "obsidian-save"
    assert shown["ended"] is True

    listed = cp(vault, tmp_path, "list")["checkpoints"]
    assert [c["id"] for c in listed] == [cp_id]
    assert listed[0]["label"] == "obsidian-save"
    assert listed[0]["has_after"] is True
    assert listed[0]["files_changed"] == 3
    assert listed[0]["time"].endswith("Z")


def test_list_is_newest_first(vault, tmp_path):
    first = cp(vault, tmp_path, "begin", "--label", "one")["id"]
    second = cp(vault, tmp_path, "begin", "--label", "two")["id"]
    ids = [c["id"] for c in cp(vault, tmp_path, "list")["checkpoints"]]
    assert ids == [second, first]


def test_undo_dry_run_changes_nothing(vault, tmp_path):
    cp_id = cp(vault, tmp_path, "begin", "--label", "x")["id"]
    simulate_run(vault)
    cp(vault, tmp_path, "end", cp_id)
    refs_before = git(vault, "for-each-ref", tmp_path=tmp_path)

    result = cp(vault, tmp_path, "undo", cp_id)

    assert result["applied"] is False
    assert result["restore"] == ["People/Ada.md", "Projects/Alpha.md"]
    assert result["delete"] == ["Synthesis/New.md"]
    assert result["refused"] == []
    assert read(vault, "People/Ada.md") == "ada REWRITTEN\n"
    assert not (vault / "Projects/Alpha.md").exists()
    assert (vault / "Synthesis/New.md").exists()
    assert git(vault, "for-each-ref", tmp_path=tmp_path) == refs_before


def test_undo_apply_restores_recreates_and_removes(vault, tmp_path):
    cp_id = cp(vault, tmp_path, "begin", "--label", "x")["id"]
    simulate_run(vault)
    cp(vault, tmp_path, "end", cp_id)

    result = cp(vault, tmp_path, "undo", cp_id, "--apply")

    assert result["applied"] is True
    assert read(vault, "People/Ada.md") == "ada v1\n"
    assert read(vault, "Projects/Alpha.md") == "alpha v1\n"
    assert not (vault / "Synthesis/New.md").exists()
    assert not (vault / "Synthesis").exists(), "emptied folder should be removed"
    assert git(vault, "status", "--porcelain", tmp_path=tmp_path) == ""


def test_undo_refuses_user_edited_files_and_restores_the_rest(vault, tmp_path, monkeypatch):
    monkeypatch.setenv("OSB_CHECKPOINT_KEEP", "2")
    cp_id = cp(vault, tmp_path, "begin", "--label", "x")["id"]
    simulate_run(vault)
    cp(vault, tmp_path, "end", cp_id)
    # Later edits fill the last checkpoint slot. Undo the oldest entry.
    newer = cp(vault, tmp_path, "begin")["id"]
    write(vault, "People/Ada.md", "ada edited by the user\n")
    write(vault, "Synthesis/New.md", "user extended the new page\n")
    cp(vault, tmp_path, "end", newer)

    result = cp(vault, tmp_path, "undo", cp_id, "--apply")

    refused = {r["path"]: r["reason"] for r in result["refused"]}
    assert set(refused) == {"People/Ada.md", "Synthesis/New.md"}
    assert all("edited" in reason for reason in refused.values())
    assert read(vault, "People/Ada.md") == "ada edited by the user\n"
    assert read(vault, "Synthesis/New.md") == "user extended the new page\n"
    assert read(vault, "Projects/Alpha.md") == "alpha v1\n"
    assert result["restore"] == ["Projects/Alpha.md"]
    listed = cp(vault, tmp_path, "list")["checkpoints"]
    assert [c["id"] for c in listed] == [result["undo_checkpoint"], newer]


def test_undo_refuses_a_deleted_note_the_user_recreated(vault, tmp_path):
    cp_id = cp(vault, tmp_path, "begin", "--label", "x")["id"]
    simulate_run(vault)
    cp(vault, tmp_path, "end", cp_id)
    write(vault, "Projects/Alpha.md", "the user wrote this fresh\n")

    result = cp(vault, tmp_path, "undo", cp_id, "--apply")

    assert [r["path"] for r in result["refused"]] == ["Projects/Alpha.md"]
    assert read(vault, "Projects/Alpha.md") == "the user wrote this fresh\n"
    assert read(vault, "People/Ada.md") == "ada v1\n"


def test_crashed_run_without_end_falls_back_to_working_tree(vault, tmp_path):
    cp_id = cp(vault, tmp_path, "begin", "--label", "crashy")["id"]
    simulate_run(vault)  # the run died before `end`

    listed = cp(vault, tmp_path, "list")["checkpoints"][0]
    assert listed["has_after"] is False
    assert listed["files_changed"] is None

    dry = cp(vault, tmp_path, "undo", cp_id)
    assert dry["fallback"] is True
    assert dry["applied"] is False
    assert "never finished" in dry["warning"]
    assert dry["restore"] == ["People/Ada.md", "Projects/Alpha.md"]
    assert (vault / "Synthesis/New.md").exists(), "default must stay a dry run"

    applied = cp(vault, tmp_path, "undo", cp_id, "--apply")
    assert applied["fallback"] is True and applied["applied"] is True
    assert read(vault, "People/Ada.md") == "ada v1\n"
    assert not (vault / "Synthesis/New.md").exists()


def _index_bytes(vault: Path, tmp_path: Path) -> bytes:
    rel = git(vault, "rev-parse", "--git-path", "index", tmp_path=tmp_path).strip()
    return (vault / rel).read_bytes()


def _messy_vault(vault: Path, tmp_path: Path) -> None:
    """One staged change, one unstaged, one untracked."""
    write(vault, "People/Ada.md", "ada staged\n")
    git(vault, "add", "People/Ada.md", tmp_path=tmp_path)
    write(vault, "Ideas/Seed.md", "seed unstaged\n")
    write(vault, "Inbox/untracked.md", "untracked\n")


def _run_everything_but_undo(vault: Path, tmp_path: Path) -> None:
    cp_id = cp(vault, tmp_path, "begin", "--label", "x")["id"]
    cp(vault, tmp_path, "end", cp_id)
    cp(vault, tmp_path, "list")
    cp(vault, tmp_path, "show", cp_id)


def test_begin_and_end_leave_index_and_status_untouched(vault, tmp_path):
    _messy_vault(vault, tmp_path)
    before = (
        _index_bytes(vault, tmp_path),
        git(vault, "diff", "--cached", tmp_path=tmp_path),
        git(vault, "status", "--porcelain", tmp_path=tmp_path),
    )

    _run_everything_but_undo(vault, tmp_path)

    after = (
        _index_bytes(vault, tmp_path),
        git(vault, "diff", "--cached", tmp_path=tmp_path),
        git(vault, "status", "--porcelain", tmp_path=tmp_path),
    )
    assert after == before
    assert "ada staged" in before[1], "the staged change must still be staged"


def test_guard_head_branch_and_worktree_unchanged(vault, tmp_path):
    """Passes on any plausible implementation; pins that nothing moves HEAD or files."""
    _messy_vault(vault, tmp_path)

    def state():
        return (
            git(vault, "rev-parse", "HEAD", tmp_path=tmp_path),
            git(vault, "symbolic-ref", "HEAD", tmp_path=tmp_path),
            {
                p.relative_to(vault).as_posix(): p.read_bytes()
                for p in vault.rglob("*")
                if p.is_file() and ".git" not in p.relative_to(vault).parts
            },
        )

    before = state()
    _run_everything_but_undo(vault, tmp_path)
    assert state() == before


def test_snapshots_only_create_refs_under_refs_osb(vault, tmp_path):
    refs_before = set(git(vault, "for-each-ref", "--format=%(refname)", tmp_path=tmp_path).split())
    cp_id = cp(vault, tmp_path, "begin", "--label", "x")["id"]
    cp(vault, tmp_path, "end", cp_id)
    refs_after = set(git(vault, "for-each-ref", "--format=%(refname)", tmp_path=tmp_path).split())

    new = refs_after - refs_before
    assert new == {
        f"refs/osb/checkpoints/{cp_id}/before",
        f"refs/osb/checkpoints/{cp_id}/after",
    }


def test_guard_existing_refs_survive_a_checkpoint(vault, tmp_path):
    """Passes on any plausible implementation; pins that no user ref is deleted."""
    refs_before = set(git(vault, "for-each-ref", "--format=%(refname)", tmp_path=tmp_path).split())
    cp(vault, tmp_path, "begin", "--label", "x")
    refs_after = set(git(vault, "for-each-ref", "--format=%(refname)", tmp_path=tmp_path).split())
    assert refs_before <= refs_after


def test_snapshot_runs_no_user_git_hooks(vault, tmp_path):
    marker = tmp_path / "hook-ran"
    for name in ("reference-transaction", "post-index-change", "pre-commit", "post-commit"):
        hook = vault / ".git" / "hooks" / name
        hook.write_text(f"#!/bin/sh\necho {name} >> '{marker}'\n", encoding="utf-8")
        hook.chmod(0o755)
    simulate_run(vault)  # make the index differ so a write would trigger hooks

    cp_id = cp(vault, tmp_path, "begin", "--label", "x")["id"]
    cp(vault, tmp_path, "end", cp_id)
    cp(vault, tmp_path, "undo", cp_id, "--apply")

    assert not marker.exists(), marker.read_text() if marker.exists() else ""


@pytest.mark.parametrize("sub", [["begin", "--label", "x"], ["end", "abc"], ["list"],
                                 ["show", "abc"], ["undo", "abc"], ["undo", "abc", "--apply"],
                                 ["prune"]])
def test_non_git_vault_skips_with_exit_zero(tmp_path, sub):
    (tmp_path / "home").mkdir()
    plain = tmp_path / "plain-vault"
    write(plain, "note.md", "hello\n")

    result = cp(plain, tmp_path, *sub)

    assert result["skipped"] is True
    assert result["message"] == SKIP_MESSAGE
    assert result["id"] is None


def test_guard_non_git_vault_is_left_alone(tmp_path):
    """Passes on any plausible implementation; pins that we never git-init for the user."""
    (tmp_path / "home").mkdir()
    plain = tmp_path / "plain-vault"
    write(plain, "note.md", "hello\n")
    cp(plain, tmp_path, "begin", "--label", "x")
    assert not (plain / ".git").exists()
    assert read(plain, "note.md") == "hello\n"


def test_missing_vault_setting_skips_with_exit_zero(tmp_path):
    (tmp_path / "home").mkdir()
    env = _env(tmp_path)
    env.pop("OBSIDIAN_VAULT_PATH", None)
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "list"], env=env, cwd=tmp_path, capture_output=True
    )
    assert proc.returncode == 0
    result = json.loads(proc.stdout)
    assert result["skipped"] is True
    assert result["message"].startswith("no vault configured")


def test_vault_path_comes_from_the_environment_when_flag_is_absent(vault, tmp_path):
    env = _env(tmp_path, OBSIDIAN_VAULT_PATH=str(vault))
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "begin", "--label", "env"],
        env=env, cwd=tmp_path, capture_output=True,
    )
    assert proc.returncode == 0
    assert json.loads(proc.stdout)["id"]


def test_vault_as_subfolder_of_a_bigger_repo(tmp_path):
    (tmp_path / "home").mkdir()
    repo = tmp_path / "bigrepo"
    repo.mkdir()
    git(repo, "init", "-q", tmp_path=tmp_path)
    write(repo, "code/app.py", "print('v1')\n")
    write(repo, "notes/People/Ada.md", "ada v1\n")
    write(repo, "notes/Projects/Alpha.md", "alpha v1\n")
    git(repo, "add", "-A", tmp_path=tmp_path)
    git(repo, "commit", "-qm", "init", tmp_path=tmp_path)
    vault = repo / "notes"

    cp_id = cp(vault, tmp_path, "begin", "--label", "x")["id"]
    write(repo, "code/app.py", "print('changed by someone else')\n")  # outside the vault
    write(repo, "notes/People/Ada.md", "ada REWRITTEN\n")
    write(repo, "notes/Fresh/New.md", "new\n")
    cp(vault, tmp_path, "end", cp_id)

    shown = cp(vault, tmp_path, "show", cp_id)
    assert shown["changed"] == ["People/Ada.md"]
    assert shown["added"] == ["Fresh/New.md"]
    assert shown["deleted"] == []

    cp(vault, tmp_path, "undo", cp_id, "--apply")
    assert read(repo, "notes/People/Ada.md") == "ada v1\n"
    assert not (repo / "notes/Fresh").exists()


def test_guard_undo_leaves_files_outside_the_vault_alone(tmp_path):
    """Passes on any plausible implementation; pins that undo stays inside the vault."""
    (tmp_path / "home").mkdir()
    repo = tmp_path / "bigrepo"
    repo.mkdir()
    git(repo, "init", "-q", tmp_path=tmp_path)
    write(repo, "code/app.py", "print('v1')\n")
    write(repo, "notes/a.md", "a v1\n")
    git(repo, "add", "-A", tmp_path=tmp_path)
    git(repo, "commit", "-qm", "init", tmp_path=tmp_path)
    cp_id = cp(repo / "notes", tmp_path, "begin", "--label", "x")["id"]
    write(repo, "code/app.py", "print('changed by someone else')\n")
    write(repo, "notes/a.md", "a v2\n")
    cp(repo / "notes", tmp_path, "end", cp_id)
    cp(repo / "notes", tmp_path, "undo", cp_id, "--apply")
    assert read(repo, "code/app.py") == "print('changed by someone else')\n"


def test_checkpoints_of_sibling_vaults_in_one_repo_do_not_mix(tmp_path):
    (tmp_path / "home").mkdir()
    repo = tmp_path / "bigrepo"
    repo.mkdir()
    git(repo, "init", "-q", tmp_path=tmp_path)
    write(repo, "a/x.md", "x\n")
    write(repo, "b/y.md", "y\n")
    git(repo, "add", "-A", tmp_path=tmp_path)
    git(repo, "commit", "-qm", "init", tmp_path=tmp_path)

    id_a = cp(repo / "a", tmp_path, "begin", "--label", "a")["id"]
    id_b = cp(repo / "b", tmp_path, "begin", "--label", "b")["id"]

    assert [c["id"] for c in cp(repo / "a", tmp_path, "list")["checkpoints"]] == [id_a]
    assert [c["id"] for c in cp(repo / "b", tmp_path, "list")["checkpoints"]] == [id_b]


def test_obsidian_workspace_files_are_ignored(vault, tmp_path):
    cp_id = cp(vault, tmp_path, "begin", "--label", "x")["id"]
    write(vault, ".obsidian/workspace.json", '{"changed": true}\n')  # tracked file
    write(vault, ".obsidian/plugins/new/data.json", "{}\n")  # new file
    write(vault, "People/Ada.md", "ada REWRITTEN\n")
    cp(vault, tmp_path, "end", cp_id)

    shown = cp(vault, tmp_path, "show", cp_id)
    assert shown["changed"] == ["People/Ada.md"]
    assert shown["added"] == []

    cp(vault, tmp_path, "undo", cp_id, "--apply")
    assert read(vault, ".obsidian/workspace.json") == '{"changed": true}\n'
    assert (vault / ".obsidian/plugins/new/data.json").exists()


def test_gitignored_files_are_not_snapshotted(vault, tmp_path):
    write(vault, ".gitignore", "scratch/\n")
    git(vault, "add", ".gitignore", tmp_path=tmp_path)
    git(vault, "commit", "-qm", "ignore", tmp_path=tmp_path)
    cp_id = cp(vault, tmp_path, "begin", "--label", "x")["id"]
    write(vault, "scratch/tmp.md", "ignored\n")
    cp(vault, tmp_path, "end", cp_id)
    assert cp(vault, tmp_path, "show", cp_id)["added"] == []


WEIRD = [
    "People/Zoe \u00c9lise.md",
    "Projects/\u65e5\u672c\u8a9e \u30ce\u30fc\u30c8.md",
    # Windows forbids `*` and `?` in file names, so only the bracket case runs there.
    "Ideas/odd [1] name.md" if os.name == "nt" else "Ideas/odd [1] *name* ?.md",
    "Ideas/-leading-dash.md",
    "Folder With Spaces/inner note.md",
]


def test_unicode_space_and_glob_characters_in_paths(vault, tmp_path):
    for rel in WEIRD:
        write(vault, rel, "v1\n")
    git(vault, "add", "-A", tmp_path=tmp_path)
    git(vault, "commit", "-qm", "weird names", tmp_path=tmp_path)
    cp_id = cp(vault, tmp_path, "begin", "--label", "x")["id"]
    for rel in WEIRD:
        write(vault, rel, "v2 rewritten\n")
    (vault / WEIRD[0]).unlink()
    write(vault, "Folder With Spaces/added \u00e9.md", "new\n")
    cp(vault, tmp_path, "end", cp_id)

    shown = cp(vault, tmp_path, "show", cp_id)
    assert shown["deleted"] == [WEIRD[0]]
    assert shown["added"] == ["Folder With Spaces/added \u00e9.md"]
    assert sorted(shown["changed"]) == sorted(WEIRD[1:])

    cp(vault, tmp_path, "undo", cp_id, "--apply")
    for rel in WEIRD:
        assert read(vault, rel) == "v1\n", rel
    assert not (vault / "Folder With Spaces/added \u00e9.md").exists()


def test_glob_characters_do_not_match_neighbouring_notes(vault, tmp_path):
    """A restore of `odd [1].md` must not also touch `odd 1.md` (pathspec globbing)."""
    write(vault, "Ideas/odd [1].md", "bracket v1\n")
    write(vault, "Ideas/odd 1.md", "plain v1\n")
    git(vault, "add", "-A", tmp_path=tmp_path)
    git(vault, "commit", "-qm", "names", tmp_path=tmp_path)
    cp_id = cp(vault, tmp_path, "begin", "--label", "x")["id"]
    write(vault, "Ideas/odd [1].md", "bracket v2\n")
    cp(vault, tmp_path, "end", cp_id)
    write(vault, "Ideas/odd 1.md", "plain edited later\n")

    result = cp(vault, tmp_path, "undo", cp_id, "--apply")

    assert result["restore"] == ["Ideas/odd [1].md"]
    assert read(vault, "Ideas/odd [1].md") == "bracket v1\n"
    assert read(vault, "Ideas/odd 1.md") == "plain edited later\n"


def test_prune_keeps_the_newest_n(vault, tmp_path):
    ids = [cp(vault, tmp_path, "begin", "--label", f"run{i}")["id"] for i in range(5)]

    result = cp(vault, tmp_path, "prune", "--keep", "2")

    assert result["pruned"] == sorted(ids)[:3]
    kept = [c["id"] for c in cp(vault, tmp_path, "list")["checkpoints"]]
    assert kept == sorted(ids, reverse=True)[:2]
    refs = git(vault, "for-each-ref", "--format=%(refname)", "refs/osb/", tmp_path=tmp_path)
    assert all(i not in refs for i in sorted(ids)[:3])


def test_begin_prunes_automatically_with_env_keep(vault, tmp_path):
    env = _env(tmp_path, OSB_CHECKPOINT_KEEP="3")
    ids = [cp(vault, tmp_path, "begin", "--label", f"r{i}", env=env)["id"] for i in range(5)]
    kept = [c["id"] for c in cp(vault, tmp_path, "list", env=env)["checkpoints"]]
    assert kept == sorted(ids, reverse=True)[:3]


def test_default_keep_is_thirty_and_env_overrides_it(monkeypatch, tmp_path):
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import vault_checkpoint as vc

    monkeypatch.setenv("OBSIDIAN_ENV_FILE", str(tmp_path / "none.env"))
    monkeypatch.delenv("OSB_CHECKPOINT_KEEP", raising=False)
    assert vc._keep_default() == 30
    monkeypatch.setenv("OSB_CHECKPOINT_KEEP", "7")
    assert vc._keep_default() == 7
    monkeypatch.setenv("OSB_CHECKPOINT_KEEP", "not a number")
    assert vc._keep_default() == 30


def test_works_with_no_git_identity_configured(vault, tmp_path):
    # useConfigOnly makes git refuse to guess an identity, as on a bare CI box.
    env = _env(
        tmp_path,
        GIT_CONFIG_COUNT="1",
        GIT_CONFIG_KEY_0="user.useConfigOnly",
        GIT_CONFIG_VALUE_0="true",
    )
    cp_id = cp(vault, tmp_path, "begin", "--label", "x", env=env)["id"]
    simulate_run(vault)
    assert cp(vault, tmp_path, "end", cp_id, env=env)["ok"] is True
    cp(vault, tmp_path, "undo", cp_id, "--apply", env=env)
    assert read(vault, "People/Ada.md") == "ada v1\n"


def test_works_in_a_repo_with_no_commits_yet(tmp_path):
    (tmp_path / "home").mkdir()
    root = tmp_path / "fresh"
    root.mkdir()
    git(root, "init", "-q", tmp_path=tmp_path)
    write(root, "a.md", "a v1\n")
    cp_id = cp(root, tmp_path, "begin", "--label", "x")["id"]
    write(root, "a.md", "a v2\n")
    write(root, "b.md", "b\n")
    cp(root, tmp_path, "end", cp_id)

    cp(root, tmp_path, "undo", cp_id, "--apply")

    assert read(root, "a.md") == "a v1\n"
    assert not (root / "b.md").exists()


def test_undo_of_an_undo(vault, tmp_path, monkeypatch):
    monkeypatch.setenv("OSB_CHECKPOINT_KEEP", "1")
    cp_id = cp(vault, tmp_path, "begin", "--label", "x")["id"]
    simulate_run(vault)
    cp(vault, tmp_path, "end", cp_id)

    first = cp(vault, tmp_path, "undo", cp_id, "--apply")
    safety = first["undo_checkpoint"]
    assert read(vault, "People/Ada.md") == "ada v1\n"
    listed = {c["id"]: c for c in cp(vault, tmp_path, "list")["checkpoints"]}
    assert list(listed) == [safety]
    assert listed[safety]["label"] == f"undo-{cp_id}"
    assert listed[safety]["has_after"] is True, "the safety checkpoint must be closed"
    assert listed[safety]["files_changed"] == 3

    second = cp(vault, tmp_path, "undo", safety, "--apply")

    assert second["fallback"] is False
    assert second["refused"] == []
    assert read(vault, "People/Ada.md") == "ada REWRITTEN\n"
    assert not (vault / "Projects/Alpha.md").exists()
    assert read(vault, "Synthesis/New.md") == "new page\n"


def test_failed_undo_keeps_the_source_checkpoint_for_retry(vault, tmp_path, monkeypatch):
    monkeypatch.setenv("OSB_CHECKPOINT_KEEP", "1")
    cp_id = cp(vault, tmp_path, "begin")["id"]
    simulate_run(vault)
    cp(vault, tmp_path, "end", cp_id)

    # Snapshots use a private index, but git restore needs the real index lock.
    lock = vault / ".git" / "index.lock"
    lock.touch()
    failed = cp(vault, tmp_path, "undo", cp_id, "--apply", rc=1)
    lock.unlink()
    assert "index.lock" in failed["error"]

    retry = cp(vault, tmp_path, "undo", cp_id, "--apply")
    assert read(vault, "People/Ada.md") == "ada v1\n"
    listed = cp(vault, tmp_path, "list")["checkpoints"]
    assert [c["id"] for c in listed] == [retry["undo_checkpoint"]]


def test_undo_rejects_zero_retention_before_writing(vault, tmp_path, monkeypatch):
    monkeypatch.setenv("OSB_CHECKPOINT_KEEP", "1")
    cp_id = cp(vault, tmp_path, "begin")["id"]
    write(vault, "People/Ada.md", "changed\n")
    cp(vault, tmp_path, "end", cp_id)
    refs = git(vault, "for-each-ref", tmp_path=tmp_path)

    monkeypatch.setenv("OSB_CHECKPOINT_KEEP", "0")
    assert cp(vault, tmp_path, "undo", cp_id)["restore"] == ["People/Ada.md"]
    failed = cp(vault, tmp_path, "undo", cp_id, "--apply", rc=1)
    assert "OSB_CHECKPOINT_KEEP" in failed["error"]
    assert read(vault, "People/Ada.md") == "changed\n"
    assert git(vault, "for-each-ref", tmp_path=tmp_path) == refs


def test_undo_twice_is_a_no_op(vault, tmp_path):
    cp_id = cp(vault, tmp_path, "begin", "--label", "x")["id"]
    simulate_run(vault)
    cp(vault, tmp_path, "end", cp_id)
    cp(vault, tmp_path, "undo", cp_id, "--apply")

    again = cp(vault, tmp_path, "undo", cp_id)

    assert again["restore"] == [] and again["delete"] == [] and again["refused"] == []
    assert again["already_matching"] == 3


def test_unknown_id_is_an_error_for_show_and_undo_but_not_for_end(vault, tmp_path):
    assert cp(vault, tmp_path, "show", "nope", rc=1)["ok"] is False
    assert cp(vault, tmp_path, "undo", "nope", "--apply", rc=1)["ok"] is False
    # `end` runs inside other commands, so a bad id must not fail them.
    assert cp(vault, tmp_path, "end", "nope", rc=0)["ok"] is False


def test_symlinked_note_round_trips(vault, tmp_path):
    if sys.platform == "win32":
        pytest.skip("symlinks need privileges on Windows")
    (vault / "People/link.md").symlink_to("Ada.md")
    git(vault, "add", "-A", tmp_path=tmp_path)
    git(vault, "commit", "-qm", "link", tmp_path=tmp_path)
    cp_id = cp(vault, tmp_path, "begin", "--label", "x")["id"]
    (vault / "People/link.md").unlink()
    (vault / "People/link.md").symlink_to("../Projects/Alpha.md")
    cp(vault, tmp_path, "end", cp_id)

    result = cp(vault, tmp_path, "undo", cp_id, "--apply")

    assert result["refused"] == []
    assert (vault / "People/link.md").readlink() == Path("Ada.md")
