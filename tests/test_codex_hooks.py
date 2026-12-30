"""Codex runs the write-time validator and the vault-first reminder.

Codex has the same PreToolUse / PostToolUse hooks as Claude Code, but nothing
registered the toolkit's hooks there, so a note Codex wrote was never checked
when it was written. Two halves are pinned here:

- validate-ai-first.sh reads Codex's apply_patch payload. Codex sends the edit
  as patch text in tool_input.command, with paths relative to cwd; the shapes
  below are copied from a live codex-cli 0.171.0 run.
- scripts/setup_codex_hooks.py adds the two handlers to hooks.json, touches no
  other hook, is idempotent, and removes only what it installed.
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
SETUP = REPO_ROOT / "scripts/setup_codex_hooks.py"

GOOD = (
    "---\ndate: 2026-12-10\ntype: tool\ntags:\n  - tool\nai-first: true\n---\n\n"
    "## For future agent\nA note that passes.\n\n# Good\n"
)
BARE = "# A note\n\nBody text.\n"


def patch(*lines: str) -> str:
    return "\n".join(["*** Begin Patch", *lines, "*** End Patch"])


def codex_payload(command: str, cwd: Path, tool: str = "apply_patch") -> str:
    # Field set of a real codex-cli 0.171.0 PostToolUse payload.
    return json.dumps({
        "session_id": "01a2600f-cd29-7ee0-99db-a70d57c6bddc",
        "turn_id": "01a2600f-d2d4-7501-9ce8-c19d55c6f6a1",
        "cwd": str(cwd),
        "hook_event_name": "PostToolUse",
        "model": "gpt",
        "permission_mode": "bypassPermissions",
        "tool_name": tool,
        "tool_input": {"command": command},
        "tool_response": "Exit code: 0\nOutput:\nSuccess.\n",
        "tool_use_id": "exec-1",
    })


def validate(vault: Path, payload: str):
    result = subprocess.run(
        [BASH, str(HOOK)], input=payload,
        env=dict(os.environ, OBSIDIAN_VAULT_PATH=str(vault)),
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)["systemMessage"] if result.stdout.strip() else ""


@pytest.fixture()
def vault(tmp_path):
    v = tmp_path / "vault"
    for rel, text in {
        "Tools/Good.md": GOOD,
        "Tools/Bad.md": BARE,
        "Tools/Also Bad.md": BARE,
        "Logs/2026-12-10.md": BARE,
        "raw/articles/Capture.md": BARE,
        "Tools/Moved.md": BARE,
    }.items():
        (v / rel).parent.mkdir(parents=True, exist_ok=True)
        (v / rel).write_text(text, encoding="utf-8")
    return v


# -- validate-ai-first.sh on apply_patch ---------------------------------------

def test_patch_that_adds_a_bad_note_warns(vault):
    msg = validate(vault, codex_payload(patch("*** Add File: Tools/Bad.md", "+# A note"), vault))
    assert "Bad.md has no frontmatter" in msg


def test_patch_warning_does_not_tell_codex_the_patch_failed(vault):
    """On a Codex PostToolUse, `decision: "block"` replaces the tool result, and a
    live run then reported apply_patch as failed although the file was written."""
    result = subprocess.run(
        [BASH, str(HOOK)],
        input=codex_payload(patch("*** Add File: Tools/Bad.md", "+# A note"), vault),
        env=dict(os.environ, OBSIDIAN_VAULT_PATH=str(vault)),
        capture_output=True, text=True, check=False,
    )
    out = json.loads(result.stdout)
    assert "decision" not in out
    assert "Bad.md has no frontmatter" in out["hookSpecificOutput"]["additionalContext"]


def test_patch_on_a_good_note_is_silent(vault):
    cmd = patch("*** Update File: Tools/Good.md", "@@", " # Good", "+Line.", "*** End of File")
    assert validate(vault, codex_payload(cmd, vault)) == ""


def test_every_file_in_a_patch_is_checked_and_reported_together(vault):
    cmd = patch(
        "*** Update File: Tools/Good.md", "+x",
        "*** Add File: Tools/Bad.md", "+x",
        "*** Update File: Tools/Also Bad.md", "+x",
    )
    msg = validate(vault, codex_payload(cmd, vault))
    assert "Bad.md has no frontmatter" in msg
    assert "Also Bad.md has no frontmatter" in msg
    assert "Good.md" not in msg.replace("Bad.md", "")


def test_a_moved_file_is_checked_at_its_new_path(vault):
    cmd = patch("*** Update File: Tools/Old.md", "*** Move to: Tools/Moved.md", "+x")
    assert "Moved.md has no frontmatter" in validate(vault, codex_payload(cmd, vault))


def test_deleted_files_and_skipped_paths_stay_silent(vault):
    cmd = patch(
        "*** Delete File: Tools/Bad.md",
        "*** Update File: Logs/2026-12-10.md", "+x",
        "*** Add File: raw/articles/Capture.md", "+x",
    )
    assert validate(vault, codex_payload(cmd, vault)) == ""


def test_patch_paths_resolve_against_the_payload_cwd(vault):
    cmd = patch("*** Update File: Bad.md", "+x")
    assert "Bad.md has no frontmatter" in validate(vault, codex_payload(cmd, vault / "Tools"))


def test_absolute_patch_paths_are_used_as_given(vault, tmp_path):
    cmd = patch(f"*** Update File: {vault / 'Tools/Bad.md'}", "+x")
    assert "Bad.md has no frontmatter" in validate(vault, codex_payload(cmd, tmp_path))


def test_patch_outside_the_vault_is_silent(vault, tmp_path):
    other = tmp_path / "elsewhere"
    other.mkdir()
    (other / "Bad.md").write_text(BARE, encoding="utf-8")
    assert validate(vault, codex_payload(patch("*** Add File: Bad.md", "+x"), other)) == ""


def test_content_lines_that_look_like_headers_are_not_paths(vault):
    cmd = patch("*** Update File: Tools/Good.md", "+*** Add File: Tools/Bad.md", "+x")
    assert validate(vault, codex_payload(cmd, vault)) == ""


def test_a_bash_payload_is_still_not_a_validator_input(vault):
    result = subprocess.run(
        [BASH, str(HOOK)],
        input=codex_payload("printf x > Tools/Bad.md", vault, tool="Bash"),
        env=dict(os.environ, OBSIDIAN_VAULT_PATH=str(vault)),
        capture_output=True, text=True, check=False,
    )
    assert result.stdout == ""


# -- the reminder on a Codex Bash payload --------------------------------------

def test_nudge_flags_a_codex_shell_write(vault, tmp_path):
    payload = json.loads(codex_payload("printf 'hello\\n' > Tools/New.md", vault, tool="Bash"))
    payload["hook_event_name"] = "PreToolUse"
    payload.pop("tool_response")
    result = subprocess.run(
        [BASH, str(NUDGE)], input=json.dumps(payload),
        env=dict(os.environ, OBSIDIAN_VAULT_PATH=str(vault), HOME=str(tmp_path / "home"),
                 OBSIDIAN_ENV_FILE=str(tmp_path / "missing.env")),
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0
    text = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
    assert "apply_patch in Codex" in text


# -- scripts/setup_codex_hooks.py ----------------------------------------------

CREW = {
    "hooks": {
        "SessionStart": [{"hooks": [{"type": "command", "command": "crew show --agent codex"}]}],
        "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "crew show --agent codex"}]}],
    }
}


def setup(tmp_path: Path, *args: str):
    env = dict(os.environ, HOME=str(tmp_path / "home"), USERPROFILE=str(tmp_path / "home"))
    env["CODEX_HOME"] = str(tmp_path / "codex")
    return subprocess.run(
        [sys.executable, str(SETUP), *args],
        env=env, capture_output=True, check=False,
    )


def hooks_file(tmp_path: Path) -> dict:
    return json.loads((tmp_path / "codex" / "hooks.json").read_text(encoding="utf-8"))


@pytest.fixture()
def codex(tmp_path):
    (tmp_path / "codex").mkdir()
    (tmp_path / "codex" / "hooks.json").write_text(json.dumps(CREW), encoding="utf-8")
    return tmp_path


def test_setup_adds_both_handlers_and_keeps_other_hooks(codex):
    result = setup(codex)
    assert result.returncode == 0, result.stderr
    hooks = hooks_file(codex)["hooks"]
    assert hooks["SessionStart"] == CREW["hooks"]["SessionStart"]
    assert hooks["UserPromptSubmit"] == CREW["hooks"]["UserPromptSubmit"]
    [post] = hooks["PostToolUse"]
    [pre] = hooks["PreToolUse"]
    assert post["matcher"] == "^apply_patch$"
    assert post["hooks"][0]["command"].endswith("validate-ai-first.sh")
    assert pre["matcher"] == "^Bash$"
    assert pre["hooks"][0]["command"].endswith("vault-first-nudge.sh")
    assert b"/hooks" in result.stdout


def test_setup_is_idempotent(codex):
    setup(codex)
    first = hooks_file(codex)
    setup(codex)
    assert hooks_file(codex) == first


def test_moving_the_hooks_replaces_the_old_handler(codex, tmp_path):
    setup(codex)
    moved = tmp_path / "moved"
    moved.mkdir()
    for name in ("validate-ai-first.sh", "vault-first-nudge.sh"):
        (moved / name).write_text("#!/bin/sh\n", encoding="utf-8")
    assert setup(codex, "--hooks-dir", str(moved)).returncode == 0
    hooks = hooks_file(codex)["hooks"]
    assert len(hooks["PostToolUse"]) == 1 and len(hooks["PreToolUse"]) == 1
    assert str(moved) in hooks["PostToolUse"][0]["hooks"][0]["command"]


def test_remove_restores_the_original_hooks(codex):
    setup(codex)
    assert setup(codex, "--remove").returncode == 0
    assert hooks_file(codex) == CREW


@pytest.mark.parametrize(("codec", "name"), [("cp1252", "\u4e2d\u6587"), ("cp936", "\U0001f4d2")])
def test_setup_emits_utf8_on_legacy_pipes(tmp_path, monkeypatch, codec, name):
    project = tmp_path / name
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setenv("PYTHONIOENCODING", codec)
    target = (project / "codex/hooks.json").resolve()
    args = ("--codex-home", "codex")

    installed = setup(tmp_path, *args)
    assert installed.returncode == 0, installed.stderr
    assert str(target) in installed.stdout.decode("utf-8")

    for script in ("validate-ai-first.sh", "vault-first-nudge.sh"):
        (project / script).touch()
    before = target.read_bytes()
    preview = setup(tmp_path, *args, "--dry-run", "--hooks-dir", ".")
    assert preview.returncode == 0, preview.stderr
    hooks = json.loads(preview.stdout.decode("utf-8"))["hooks"]
    assert name in hooks["PostToolUse"][0]["hooks"][0]["command"]
    assert target.read_bytes() == before

    removed = setup(tmp_path, *args, "--remove")
    assert removed.returncode == 0, removed.stderr
    assert str(target) in removed.stdout.decode("utf-8")
    assert hooks_file(project)["hooks"] == {}


@pytest.mark.parametrize("edit", ["timeout", "old_matcher"])
def test_reinstall_replaces_the_command_and_keeps_its_sibling(codex, edit):
    assert setup(codex).returncode == 0
    [current] = hooks_file(codex)["hooks"]["PostToolUse"]
    config = hooks_file(codex)
    [post] = config["hooks"]["PostToolUse"]
    if edit == "timeout":
        post["hooks"][0]["timeout"] = 42
    else:
        post["matcher"] = "^old_tool$"
    other = {"type": "command", "command": "another tool"}
    post["hooks"].append(other)
    (codex / "codex/hooks.json").write_text(json.dumps(config), encoding="utf-8")

    sibling = {"matcher": post["matcher"], "hooks": [other]}
    assert setup(codex).returncode == 0
    assert hooks_file(codex)["hooks"]["PostToolUse"] == [sibling, current]
    assert setup(codex, "--remove").returncode == 0
    assert hooks_file(codex)["hooks"] == {**CREW["hooks"], "PostToolUse": [sibling]}


def test_codex_homes_can_be_removed_independently(codex):
    other = codex / "second"
    assert setup(codex).returncode == 0
    assert setup(codex, "--codex-home", str(other)).returncode == 0
    path = other / "hooks.json"
    before = path.read_bytes()
    preview = setup(codex, "--remove", "--dry-run")
    assert json.loads(preview.stdout) == CREW
    assert hooks_file(codex) != CREW
    assert setup(codex, "--remove").returncode == 0
    assert hooks_file(codex) == CREW
    assert path.read_bytes() == before
    assert setup(codex, "--codex-home", str(other), "--remove").returncode == 0
    assert json.loads(path.read_bytes())["hooks"] == {}


@pytest.mark.parametrize("edit", ["missing", "timeout"])
def test_upgrading_one_legacy_home_still_allows_removing_the_other(codex, edit):
    assert setup(codex).returncode == 0
    original = hooks_file(codex)
    config = hooks_file(codex)
    hooks = config["hooks"]
    commands = [hooks[event][0]["hooks"][0]["command"] for event in ("PostToolUse", "PreToolUse")]
    state = codex / "home/.config/obsidian-second-brain/codex_hooks.json"
    state.write_text(json.dumps({"commands": commands}), encoding="utf-8")

    if edit == "missing":
        del hooks["PreToolUse"]
    else:
        hooks["PostToolUse"][0]["hooks"][0]["timeout"] = 42
    other = codex / "second"
    other.mkdir()
    for home in (codex / "codex", other):
        (home / "hooks.json").write_text(json.dumps(config), encoding="utf-8")

    assert setup(codex).returncode == 0
    assert hooks_file(codex) == original
    assert setup(codex, "--remove").returncode == 0
    assert hooks_file(codex) == CREW
    assert json.loads(state.read_bytes())["commands"] == commands
    assert setup(codex, "--codex-home", str(other), "--remove").returncode == 0
    assert json.loads((other / "hooks.json").read_bytes()) == CREW


def test_dry_run_writes_nothing(codex):
    result = setup(codex, "--dry-run")
    assert result.returncode == 0
    assert "PostToolUse" in json.loads(result.stdout)["hooks"]
    assert hooks_file(codex) == CREW
    assert not (codex / "home/.config/obsidian-second-brain/codex_hooks.json").exists()


def test_missing_hook_files_change_nothing(codex, monkeypatch):
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252")
    missing = codex / "\u811a\u672c"
    result = setup(codex, "--hooks-dir", str(missing))
    assert result.returncode == 1
    assert str(missing.resolve()) in result.stderr.decode("utf-8")
    assert hooks_file(codex) == CREW


@pytest.mark.parametrize("text", [
    '{"hooks": []}',
    '{"hooks": {"PreToolUse": [{"matcher": "Other", "hooks": {}}]}}',
])
def test_a_broken_hooks_file_is_left_alone(codex, text):
    (codex / "codex" / "hooks.json").write_text(text, encoding="utf-8")
    result = setup(codex)
    assert result.returncode == 1
    assert (codex / "codex" / "hooks.json").read_text(encoding="utf-8") == text
