"""Cursor runs the write-time validator and the vault-first reminder.

Cursor runs the Claude Code plugin's hooks (Third-Party Imports, on by
default), mapping Bash to Shell and Write/Edit to Write, but the reminder only
listened for Bash. Installs without the plugin get the hooks through
scripts/setup_cursor_hooks.py. Three halves are pinned here:

- validate-ai-first.sh reads Cursor's postToolUse payload: every write and edit
  arrives as tool_name Write with an absolute tool_input.file_path.
- the reminder reads Cursor's Shell payload, where cwd is empty and the command
  runs in the first workspace root, and under Cursor it ignores the
  CLAUDE_PLUGIN_ROOT that Cursor leaks from another plugin.
- scripts/setup_cursor_hooks.py adds the two entries to hooks.json, touches no
  other hook, is idempotent, removes only what it installed, and writes
  nothing when the Claude Code plugin is installed (Cursor would run both).

Payload shapes are copied from a live cursor-agent 2026.12.02 run.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from _bash import BASH

REPO_ROOT = Path(__file__).resolve().parents[1]
HOOK = REPO_ROOT / "hooks/validate-ai-first.sh"
NUDGE = REPO_ROOT / "hooks/vault-first-nudge.sh"
SETUP = REPO_ROOT / "scripts/setup_cursor_hooks.py"

GOOD = (
    "---\ndate: 2026-12-10\ntype: tool\ntags:\n  - tool\nai-first: true\n---\n\n"
    "## For future agent\nA note that passes.\n\n# Good\n"
)
BARE = "# A note\n\nBody text.\n"


def base_env(tmp_path: Path, vault: Path, **extra: str) -> dict:
    env = dict(os.environ, OBSIDIAN_VAULT_PATH=str(vault), HOME=str(tmp_path / "home"),
               USERPROFILE=str(tmp_path / "home"),
               OBSIDIAN_ENV_FILE=str(tmp_path / "missing.env"))
    for key in ("CURSOR_VERSION", "CURSOR_PROJECT_DIR", "CLAUDE_PLUGIN_ROOT",
                "OSB_VAULT_NUDGE", "OSB_VAULT_WRITE_NUDGE"):
        env.pop(key, None)
    env.update(extra)
    return env


def write_payload(path: Path, workspace: Path) -> str:
    # Field set of a real cursor-agent 2026.12.02 postToolUse payload.
    return json.dumps({
        "tool_name": "Write",
        "tool_input": {"file_path": str(path), "content": "plain text\n"},
        "tool_output": json.dumps({"file_path": str(path), "success": True}),
        "duration": 32.2,
        "tool_use_id": "call-1",
        "session_id": "fcd46d4a-3bf4-445d-8f82-2418fba218a8",
        "hook_event_name": "postToolUse",
        "workspace_roots": [str(workspace)],
        "cursor_version": "2026.12.02-8b70b6c",
    })


def shell_payload(command: str, workspace: Path, session: str = "cursor-s1") -> str:
    # Field set of a real cursor-agent 2026.12.02 preToolUse payload on Shell.
    return json.dumps({
        "tool_name": "Shell",
        "tool_input": {"command": command, "cwd": "", "timeout": 30000},
        "tool_use_id": "0e564fa6",
        "cwd": "",
        "session_id": session,
        "hook_event_name": "preToolUse",
        "workspace_roots": [str(workspace)],
        "cursor_version": "2026.12.02-8b70b6c",
    })


@pytest.fixture()
def vault(tmp_path):
    v = tmp_path / "vault"
    for rel, text in {"Ideas/Good.md": GOOD, "Ideas/Bad Note.md": BARE,
                      "Logs/2026-12-10.md": BARE}.items():
        (v / rel).parent.mkdir(parents=True, exist_ok=True)
        (v / rel).write_text(text, encoding="utf-8")
    return v


def run(script: Path, payload: str, env: dict, cwd: Path | None = None) -> str:
    result = subprocess.run([BASH, str(script)], input=payload, env=env, cwd=cwd,
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return result.stdout


def context(out: str) -> str:
    return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out.strip() else ""


# -- validate-ai-first.sh on Cursor's Write ------------------------------------

def test_a_bad_note_written_by_cursor_warns(vault, tmp_path):
    out = run(HOOK, write_payload(vault / "Ideas/Bad Note.md", vault), base_env(tmp_path, vault))
    assert "Bad Note.md has no frontmatter" in context(out)


def test_a_good_note_and_a_skipped_path_stay_silent(vault, tmp_path):
    env = base_env(tmp_path, vault)
    assert run(HOOK, write_payload(vault / "Ideas/Good.md", vault), env) == ""
    assert run(HOOK, write_payload(vault / "Logs/2026-12-10.md", vault), env) == ""


# -- the reminder on Cursor's Shell --------------------------------------------

def test_a_relative_shell_write_resolves_against_the_workspace_root(vault, tmp_path):
    """Cursor sends cwd empty and runs user hooks from ~/.cursor/, so the
    process cwd is the wrong folder; the workspace root is where the shell runs."""
    elsewhere = tmp_path / "dot-cursor"
    elsewhere.mkdir()
    out = run(NUDGE, shell_payload("printf 'x\\n' > Ideas/Shell.md", vault),
              base_env(tmp_path, vault, CURSOR_VERSION="2026.12.02"), cwd=elsewhere)
    text = context(out)
    assert "write-time check" in text
    assert "Write in Cursor" in text


def test_a_vault_grep_through_cursor_shell_gets_the_search_reminder(vault, tmp_path):
    out = run(NUDGE, shell_payload("grep -rn plain .", vault),
              base_env(tmp_path, vault, CURSOR_VERSION="2026.12.02"), cwd=tmp_path)
    assert "_export/" in context(out)


def test_a_shell_call_outside_the_vault_is_silent(vault, tmp_path):
    other = tmp_path / "project"
    other.mkdir()
    env = base_env(tmp_path, vault, CURSOR_VERSION="2026.12.02")
    assert run(NUDGE, shell_payload("echo outside-ok", vault), env) == ""
    assert run(NUDGE, shell_payload("printf x > notes.md", other), env) == ""


def test_under_cursor_the_reminder_names_its_own_folder(vault, tmp_path):
    """Cursor leaks CLAUDE_PLUGIN_ROOT from another plugin into user hooks (seen
    live: a Vercel plugin folder); the printed command must not point there."""
    out = run(NUDGE, shell_payload("printf x > Ideas/A.md", vault),
              base_env(tmp_path, vault, CURSOR_VERSION="2026.12.02",
                       CLAUDE_PLUGIN_ROOT="/elsewhere/vercel"))
    text = context(out)
    assert "/elsewhere/vercel" not in text
    assert f'--directory "{REPO_ROOT}"' in text


def test_outside_cursor_the_plugin_root_still_wins(vault, tmp_path):
    # A real folder, not "/opt/osb": Git Bash on Windows rewrites a POSIX-looking
    # environment value into C:/Program Files/Git/... before Python reads it.
    root = str(tmp_path / "osb")
    out = run(NUDGE, shell_payload("printf x > Ideas/A.md", vault),
              base_env(tmp_path, vault, CLAUDE_PLUGIN_ROOT=root))
    assert f'--directory "{root}"' in context(out)


# -- scripts/setup_cursor_hooks.py ---------------------------------------------

CREW = {
    "version": 1,
    "hooks": {
        "sessionStart": [{"command": "crew show --agent cursor --hook"}],
        "postToolUse": [{"command": "crew show --agent cursor --hook"}],
    },
}


def setup(tmp_path: Path, *args: str, directory: Path | None = None, **extra_env: str):
    env = dict(os.environ, HOME=str(tmp_path / "home"), USERPROFILE=str(tmp_path / "home"))
    env.pop("CLAUDE_CONFIG_DIR", None)
    env.update(extra_env)
    return subprocess.run(
        [sys.executable, str(SETUP), "--cursor-dir", str(directory or tmp_path / "cursor"), *args],
        env=env, capture_output=True, check=False,
    )


def hooks_file(tmp_path: Path) -> dict:
    return json.loads((tmp_path / "cursor" / "hooks.json").read_text(encoding="utf-8"))


@pytest.fixture()
def cursor(tmp_path):
    (tmp_path / "cursor").mkdir()
    (tmp_path / "cursor" / "hooks.json").write_text(json.dumps(CREW), encoding="utf-8")
    return tmp_path


def test_setup_adds_both_entries_and_keeps_other_hooks(cursor):
    result = setup(cursor)
    assert result.returncode == 0, result.stderr
    config = hooks_file(cursor)
    assert config["version"] == 1
    hooks = config["hooks"]
    assert hooks["sessionStart"] == CREW["hooks"]["sessionStart"]
    assert hooks["postToolUse"][0] == CREW["hooks"]["postToolUse"][0]
    post = hooks["postToolUse"][1]
    [pre] = hooks["preToolUse"]
    assert post["matcher"] == "Write" and post["command"].endswith("validate-ai-first.sh")
    assert pre["matcher"] == "Shell" and pre["command"].endswith("vault-first-nudge.sh")
    assert 0 < pre["timeout"] <= 10 and 0 < post["timeout"] <= 10


def test_setup_into_a_missing_file_creates_it(tmp_path):
    assert setup(tmp_path).returncode == 0
    hooks = hooks_file(tmp_path)
    assert hooks["version"] == 1
    assert set(hooks["hooks"]) == {"postToolUse", "preToolUse"}


def test_setup_is_idempotent(cursor):
    setup(cursor)
    first = hooks_file(cursor)
    setup(cursor)
    assert hooks_file(cursor) == first


def test_moving_the_hooks_replaces_the_old_entries(cursor, tmp_path):
    setup(cursor)
    moved = tmp_path / "moved"
    moved.mkdir()
    for name in ("validate-ai-first.sh", "vault-first-nudge.sh"):
        (moved / name).write_text("#!/bin/sh\n", encoding="utf-8")
    assert setup(cursor, "--hooks-dir", str(moved)).returncode == 0
    hooks = hooks_file(cursor)["hooks"]
    assert len(hooks["postToolUse"]) == 2 and len(hooks["preToolUse"]) == 1
    assert str(moved) in hooks["postToolUse"][1]["command"]


def test_remove_restores_the_original_hooks(cursor):
    setup(cursor)
    assert setup(cursor, "--remove").returncode == 0
    assert hooks_file(cursor) == CREW


@pytest.mark.parametrize(("codec", "name"), [("cp1252", "\u4e2d\u6587"), ("cp936", "\U0001f4d2")])
def test_setup_emits_utf8_on_legacy_pipes(tmp_path, monkeypatch, codec, name):
    project = tmp_path / name
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setenv("PYTHONIOENCODING", codec)
    directory = Path("cursor")
    target = (project / directory / "hooks.json").resolve()

    installed = setup(tmp_path, directory=directory)
    assert installed.returncode == 0, installed.stderr
    assert str(target) in installed.stdout.decode("utf-8")

    for script in ("validate-ai-first.sh", "vault-first-nudge.sh"):
        (project / script).touch()
    before = target.read_bytes()
    preview = setup(tmp_path, "--dry-run", "--hooks-dir", ".", directory=directory)
    assert preview.returncode == 0, preview.stderr
    hooks = json.loads(preview.stdout.decode("utf-8"))["hooks"]
    assert name in hooks["postToolUse"][0]["command"]
    assert target.read_bytes() == before

    removed = setup(tmp_path, "--remove", directory=directory)
    assert removed.returncode == 0, removed.stderr
    assert str(target) in removed.stdout.decode("utf-8")
    assert hooks_file(project)["hooks"] == {}


def test_setup_refreshes_changed_hook_options_without_duplicates(cursor):
    assert setup(cursor).returncode == 0
    installed = hooks_file(cursor)
    config = hooks_file(cursor)
    config["hooks"]["postToolUse"][-1]["timeout"] = 42
    config["hooks"]["preToolUse"][0]["matcher"] = "Bash"
    (cursor / "cursor/hooks.json").write_text(json.dumps(config), encoding="utf-8")
    assert setup(cursor).returncode == 0
    assert hooks_file(cursor) == installed
    assert setup(cursor, "--remove").returncode == 0
    assert hooks_file(cursor) == CREW


def test_moving_hooks_preserves_other_project_installations(cursor):
    other = cursor / "project/.cursor"
    for name in ("alternate", "moved"):
        folder = cursor / name
        folder.mkdir()
        for script in ("validate-ai-first.sh", "vault-first-nudge.sh"):
            (folder / script).touch()
    assert setup(cursor).returncode == 0
    assert setup(cursor, "--hooks-dir", str(cursor / "alternate"), directory=other).returncode == 0
    path = other / "hooks.json"
    before = path.read_bytes()

    assert setup(cursor, "--hooks-dir", str(cursor / "moved")).returncode == 0
    hooks = hooks_file(cursor)["hooks"]
    assert len(hooks["postToolUse"]) == 2 and len(hooks["preToolUse"]) == 1
    assert str(cursor / "moved") in hooks["postToolUse"][1]["command"]
    assert setup(cursor, "--remove").returncode == 0
    assert hooks_file(cursor) == CREW
    assert path.read_bytes() == before
    assert setup(cursor, "--remove", directory=other).returncode == 0
    assert json.loads(path.read_bytes()) == {"version": 1, "hooks": {}}


@pytest.mark.parametrize("reinstall", [False, True])
def test_legacy_commands_still_remove_a_partial_install_in_another_project(cursor, reinstall):
    other = cursor / "project/.cursor"
    assert setup(cursor).returncode == 0
    assert setup(cursor, directory=other).returncode == 0
    config = hooks_file(cursor)
    hooks = config["hooks"]
    commands = [hooks[event][-1]["command"] for event in ("postToolUse", "preToolUse")]
    state = cursor / "home/.config/obsidian-second-brain/cursor_hooks.json"
    state.write_text(json.dumps({"commands": commands}), encoding="utf-8")

    del hooks["preToolUse"]
    hooks["postToolUse"][-1]["timeout"] = 42
    (cursor / "cursor/hooks.json").write_text(json.dumps(config), encoding="utf-8")
    if reinstall:
        assert setup(cursor, directory=other).returncode == 0
    assert setup(cursor, "--remove", directory=other).returncode == 0
    assert json.loads((other / "hooks.json").read_bytes()) == {"version": 1, "hooks": {}}
    assert setup(cursor, "--remove").returncode == 0
    assert hooks_file(cursor) == CREW


def test_dry_run_writes_nothing(cursor):
    result = setup(cursor, "--dry-run")
    assert result.returncode == 0
    assert "preToolUse" in json.loads(result.stdout)["hooks"]
    assert hooks_file(cursor) == CREW
    assert not (cursor / "home/.config/obsidian-second-brain/cursor_hooks.json").exists()


def test_missing_hook_files_change_nothing(cursor, monkeypatch):
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252")
    missing = cursor / "\u811a\u672c"
    result = setup(cursor, "--hooks-dir", str(missing))
    assert result.returncode == 1
    assert str(missing.resolve()) in result.stderr.decode("utf-8")
    assert hooks_file(cursor) == CREW


@pytest.mark.parametrize("text", ['{"version": 2, "hooks": {}}', '{"hooks": []}',
                                  '{"version": 1, "hooks": {"preToolUse": {}}}'])
def test_an_unknown_or_broken_hooks_file_is_left_alone(cursor, text):
    (cursor / "cursor" / "hooks.json").write_text(text, encoding="utf-8")
    assert setup(cursor).returncode == 1
    assert (cursor / "cursor" / "hooks.json").read_text(encoding="utf-8") == text


def plugin_home(tmp_path: Path, config: Path | None = None) -> None:
    plugins = (config or tmp_path / "home" / ".claude") / "plugins"
    plugins.mkdir(parents=True)
    (plugins / "installed_plugins.json").write_text(json.dumps({"version": 2, "plugins": {
        "obsidian-second-brain@obsidian-second-brain": [{"scope": "user"}]}}), encoding="utf-8")


def test_setup_writes_nothing_beside_the_claude_code_plugin(cursor):
    """Cursor already runs the plugin's hooks; both copies fired in a live run."""
    plugin_home(cursor)
    result = setup(cursor)
    assert result.returncode == 0
    assert b"Third-Party Imports" in result.stdout
    assert hooks_file(cursor) == CREW


def test_setup_writes_nothing_beside_a_plugin_under_claude_config_dir(cursor):
    """Claude Code keeps its plugins in $CLAUDE_CONFIG_DIR when the variable is set."""
    config = cursor / "claude-config"
    plugin_home(cursor, config)
    result = setup(cursor, CLAUDE_CONFIG_DIR=str(config))
    assert result.returncode == 0
    assert b"Third-Party Imports" in result.stdout
    assert hooks_file(cursor) == CREW


def test_force_installs_beside_the_plugin_and_remove_still_works(cursor):
    plugin_home(cursor)
    assert setup(cursor, "--force").returncode == 0
    assert "preToolUse" in hooks_file(cursor)["hooks"]
    assert setup(cursor, "--remove").returncode == 0
    assert hooks_file(cursor) == CREW
