"""Tests for the vault-first nudge hook (hooks/vault-first-nudge.sh + .py).

The hook is a PreToolUse reminder: when a Grep, Glob or Bash call searches the
vault broadly, it adds one short note that OSB search skips stale copies under
_export/, .trash/ and backups. It must never block, never fail a call, and
stay quiet everywhere else. Every test feeds the real hook JSON on stdin with a
throwaway vault and home folder, so nothing touches a real vault or cache.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from _bash import BASH

REPO_ROOT = Path(__file__).resolve().parents[1]
HOOK_SH = REPO_ROOT / "hooks" / "vault-first-nudge.sh"
HOOK_PY = REPO_ROOT / "hooks" / "vault_first_nudge.py"

pytestmark = pytest.mark.skipif(os.name == "nt", reason="path fixtures are POSIX")


class Box:
    def __init__(self, tmp_path: Path):
        self.root = tmp_path
        self.home = tmp_path / "home"
        self.home.mkdir()
        # A space in the folder name is deliberate: quoting is half the job.
        self.vault = self.home / "My Vault"
        (self.vault / "notes").mkdir(parents=True)
        (self.vault / "_export").mkdir()
        (self.vault / "note.md").write_text("synthetic note\n", encoding="utf-8")
        (self.vault / "notes" / "idea.md").write_text("synthetic idea\n", encoding="utf-8")
        self.outside = tmp_path / "elsewhere"
        self.outside.mkdir()
        (self.outside / "file.txt").write_text("outside\n", encoding="utf-8")

    @property
    def state(self) -> Path:
        return self.home / ".config" / "obsidian-second-brain" / "vault-nudge"

    def env(self, **extra: str) -> dict:
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("OBSIDIAN_", "OSB_"))}
        env.update({
            "HOME": str(self.home), "USERPROFILE": str(self.home),
            "OBSIDIAN_VAULT_PATH": str(self.vault),
            "OBSIDIAN_ENV_FILE": str(self.root / "no-such.env"),
        })
        env.update(extra)
        return env

    def run(self, payload, raw: str | None = None, script: Path = HOOK_SH, **extra: str):
        cmd = [BASH, str(script)] if script.suffix == ".sh" else [sys.executable, str(script)]
        stdin = raw if raw is not None else json.dumps(payload)
        r = subprocess.run(cmd, input=stdin, env=self.env(**extra),
                           capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, f"hook must never fail or block: rc={r.returncode} {r.stderr}"
        return r.stdout

    def call(self, tool: str, tool_input: dict, cwd: Path | None = None,
             session: str = "sess-1", **extra: str) -> str:
        return self.run({
            "hook_event_name": "PreToolUse", "session_id": session,
            "cwd": str(cwd or self.outside), "tool_name": tool, "tool_input": tool_input,
        }, **extra)

    def bash(self, command: str, **kw) -> str:
        return self.call("Bash", {"command": command}, **kw)


@pytest.fixture()
def box(tmp_path):
    return Box(tmp_path)


def nudged(out: str) -> bool:
    """True when the output is exactly the PreToolUse additionalContext shape."""
    if not out.strip():
        return False
    data = json.loads(out)
    assert list(data) == ["hookSpecificOutput"], data
    inner = data["hookSpecificOutput"]
    assert sorted(inner) == ["additionalContext", "hookEventName"], inner
    assert inner["hookEventName"] == "PreToolUse"
    assert isinstance(inner["additionalContext"], str) and inner["additionalContext"]
    return True


# -- Grep ---------------------------------------------------------------------

def test_grep_on_vault_root_nudges(box):
    assert nudged(box.call("Grep", {"pattern": "foo", "path": str(box.vault)}))


def test_grep_on_folder_inside_vault_nudges(box):
    assert nudged(box.call("Grep", {"pattern": "foo", "path": str(box.vault / "notes")}))


def test_grep_without_path_and_cwd_in_vault_nudges(box):
    assert nudged(box.call("Grep", {"pattern": "foo"}, cwd=box.vault / "notes"))


def test_grep_without_path_and_cwd_outside_is_silent(box):
    assert not nudged(box.call("Grep", {"pattern": "foo"}, cwd=box.outside))


def test_grep_pinned_to_one_note_is_silent(box):
    assert not nudged(box.call("Grep", {"pattern": "foo", "path": str(box.vault / "note.md")}))


def test_grep_pinned_to_one_file_via_relative_path_is_silent(box):
    assert not nudged(box.call("Grep", {"pattern": "foo", "path": "note.md"}, cwd=box.vault))


def test_grep_outside_vault_is_silent(box):
    assert not nudged(box.call("Grep", {"pattern": "foo", "path": str(box.outside)}))


def test_grep_on_a_sibling_with_the_vault_name_as_prefix_is_silent(box):
    sibling = box.home / "My Vault backup-notes"
    sibling.mkdir()
    assert not nudged(box.call("Grep", {"pattern": "foo", "path": str(sibling)}))


# -- Glob ---------------------------------------------------------------------

def test_glob_in_vault_nudges(box):
    assert nudged(box.call("Glob", {"pattern": "**/*.md", "path": str(box.vault)}))


def test_glob_without_path_and_cwd_in_vault_nudges(box):
    assert nudged(box.call("Glob", {"pattern": "**/*.md"}, cwd=box.vault))


def test_glob_with_absolute_pattern_inside_vault_nudges(box):
    assert nudged(box.call("Glob", {"pattern": f"{box.vault}/**/*.md"}))


def test_glob_outside_vault_is_silent(box):
    assert not nudged(box.call("Glob", {"pattern": "**/*.txt", "path": str(box.outside)}))


# -- Bash: fires --------------------------------------------------------------

def test_bash_grep_recursive_on_vault_nudges(box):
    assert nudged(box.bash(f'grep -r foo "{box.vault}"'))


def test_bash_grep_with_escaped_spaces_nudges(box):
    escaped = str(box.vault).replace(" ", r"\ ")
    assert nudged(box.bash(f"grep -rn foo {escaped}/notes"))


def test_bash_grep_with_single_quotes_nudges(box):
    assert nudged(box.bash(f"grep -ril 'foo bar' '{box.vault}'"))


def test_bash_tilde_path_nudges(box):
    assert nudged(box.bash('grep -r foo "$HOME/My Vault"'))
    assert nudged(box.bash("rg foo ~/'My Vault'"))


def test_bash_rg_without_path_and_cwd_in_vault_nudges(box):
    assert nudged(box.bash("rg foo", cwd=box.vault))


def test_bash_rg_with_flag_values_and_cwd_in_vault_nudges(box):
    assert nudged(box.bash("rg -g '*.md' -t md -A 2 foo", cwd=box.vault))


def test_bash_grep_recursive_dot_with_cwd_in_vault_nudges(box):
    assert nudged(box.bash("grep -rn foo .", cwd=box.vault))


def test_bash_grep_recursion_flags_without_a_path_nudge(box):
    # One session each: four reminders in one session would hit the cap.
    for n, command in enumerate(("grep -rn foo", "grep --recursive foo",
                                 "grep -d recurse foo", "rgrep foo")):
        assert nudged(box.bash(command, cwd=box.vault, session=f"recur-{n}")), command


def test_bash_find_in_vault_nudges(box):
    assert nudged(box.bash(f'find "{box.vault}" -name "*.md" -mtime -3'))
    assert nudged(box.bash("find . -name '*.md'", cwd=box.vault))
    assert nudged(box.bash("find", cwd=box.vault))


def test_bash_fd_and_git_grep_nudge(box):
    assert nudged(box.bash(f'fd idea "{box.vault}"'))
    assert nudged(box.bash("git grep foo", cwd=box.vault))
    assert nudged(box.bash(f'git -C "{box.vault}" grep foo'))


def test_bash_search_after_cd_into_vault_nudges(box):
    assert nudged(box.bash(f'cd "{box.vault}" && grep -r foo .'))


def test_bash_search_inside_a_pipeline_and_with_env_prefix_nudges(box):
    assert nudged(box.bash(f'LC_ALL=C grep -rn foo "{box.vault}" 2>/dev/null | head -20'))
    assert nudged(box.bash(f'sudo -n rg foo "{box.vault}"'))
    assert nudged(box.bash(f'echo start; find "{box.vault}" -type f'))


# -- Bash: silent -------------------------------------------------------------

def test_bash_plain_reads_are_silent(box):
    assert not nudged(box.bash(f'cat "{box.vault}/note.md"'))
    assert not nudged(box.bash("ls", cwd=box.vault))
    assert not nudged(box.bash("git status", cwd=box.vault))
    assert not nudged(box.bash(f'ls -la "{box.vault}"'))
    assert not nudged(box.bash("cat note.md", cwd=box.vault))


def test_bash_search_outside_vault_is_silent(box):
    assert not nudged(box.bash(f'grep -r foo "{box.outside}"'))
    assert not nudged(box.bash("rg foo", cwd=box.outside))
    assert not nudged(box.bash(f'find "{box.outside}" -name "*.txt"'))


def test_bash_search_pinned_to_one_note_is_silent(box):
    assert not nudged(box.bash(f'grep -n foo "{box.vault}/note.md"'))


def test_bash_pattern_is_not_mistaken_for_a_vault_path(box):
    # cwd is the vault but the only path operand is elsewhere: the pattern word
    # must not be read as a relative path inside the vault.
    assert not nudged(box.bash(f'grep -r foo "{box.outside}"', cwd=box.vault))
    assert not nudged(box.bash(f'rg -g "*.md" foo "{box.outside}"', cwd=box.vault))


def test_bash_grep_fed_by_a_pipe_is_silent(box):
    assert not nudged(box.bash("cat note.md | grep foo", cwd=box.vault))
    assert not nudged(box.bash("echo hi | rg foo", cwd=box.vault))
    assert not nudged(box.bash("grep foo", cwd=box.vault))  # no -r: reads stdin


def test_bash_mentioning_the_vault_without_searching_is_silent(box):
    assert not nudged(box.bash(
        f'uv run --directory /x python scripts/vault_search.py "grep {box.vault}"'))
    assert not nudged(box.bash(f'echo "grep -r foo {box.vault}"'))


def test_bash_redirect_digits_are_not_paths(box):
    # "2>/dev/null" must not leave a stray "2" that reads as a path inside the vault.
    assert not nudged(box.bash(f'grep -r foo "{box.outside}" 2>/dev/null', cwd=box.vault))
    assert not nudged(box.bash(f'rg foo "{box.outside}" > out.txt', cwd=box.vault))


def test_guard_unbalanced_quote_is_silent_not_an_error(box):
    assert not nudged(box.bash("echo 'unterminated", cwd=box.vault))


def test_read_and_other_tools_are_never_nudged(box):
    # cwd inside the vault and a vault path in the input: a search tool would fire.
    for tool in ("Read", "Edit", "Write", "WebFetch"):
        out = box.call(tool, {"file_path": str(box.vault / "note.md"), "path": str(box.vault)},
                       cwd=box.vault)
        assert not nudged(out), tool


# -- cap, off switch, fail open ------------------------------------------------

def test_fourth_call_in_a_session_is_silent(box):
    results = [nudged(box.call("Grep", {"pattern": "x", "path": str(box.vault)}))
               for _ in range(5)]
    assert results == [True, True, True, False, False]


def test_sessions_have_separate_caps(box):
    for _ in range(3):
        assert nudged(box.call("Grep", {"pattern": "x", "path": str(box.vault)}, session="A"))
    assert not nudged(box.call("Grep", {"pattern": "x", "path": str(box.vault)}, session="A"))
    assert nudged(box.call("Grep", {"pattern": "x", "path": str(box.vault)}, session="B"))


def test_silent_calls_do_not_use_up_the_cap(box):
    for _ in range(6):
        assert not nudged(box.bash("ls", cwd=box.vault))
    assert nudged(box.call("Grep", {"pattern": "x", "path": str(box.vault)}))


def test_session_id_cannot_escape_the_state_folder(box):
    out = box.call("Grep", {"pattern": "x", "path": str(box.vault)}, session="../../evil/x")
    assert nudged(out)
    assert not (box.home / "evil").exists()
    assert not (box.home / ".config" / "evil").exists()
    assert all(p.parent == box.state for p in box.state.iterdir())


def test_missing_session_id_is_silent(box):
    out = box.run({"tool_name": "Grep", "cwd": str(box.outside),
                   "tool_input": {"pattern": "x", "path": str(box.vault)}})
    assert not nudged(out)


def test_stale_state_files_are_pruned_when_a_new_session_starts(box):
    box.call("Grep", {"pattern": "x", "path": str(box.vault)}, session="old")
    stale = box.state / "old.1"
    old = time.time() - 10 * 24 * 3600
    os.utime(stale, (old, old))
    fresh = box.state / "recent.1"
    fresh.write_text("", encoding="utf-8")
    box.call("Grep", {"pattern": "x", "path": str(box.vault)}, session="brand-new")
    assert not stale.exists()
    assert fresh.exists()


def test_off_switch_is_silent(box):
    assert not nudged(box.call("Grep", {"pattern": "x", "path": str(box.vault)},
                               OSB_VAULT_NUDGE="0"))
    assert not nudged(box.bash(f'grep -r foo "{box.vault}"', OSB_VAULT_NUDGE="0"))


def test_off_switch_works_from_the_config_file_too(box):
    cfg = box.root / "toolkit.env"
    cfg.write_text(f"OBSIDIAN_VAULT_PATH={box.vault}\nOSB_VAULT_NUDGE=0\n", encoding="utf-8")
    out = box.run({"session_id": "s", "cwd": str(box.outside), "tool_name": "Grep",
                   "tool_input": {"pattern": "x", "path": str(box.vault)}},
                  script=HOOK_PY, OBSIDIAN_ENV_FILE=str(cfg), OBSIDIAN_VAULT_PATH="")
    assert not nudged(out)


def _python_stubs(box, script_body: str) -> dict:
    """A PATH whose python3 answers `-c` probes but runs `script_body` for the hook."""
    stubs = box.root / "stubs"
    stubs.mkdir(exist_ok=True)
    marker = box.root / "python-ran"
    for name in ("python3", "python"):
        stub = stubs / name
        stub.write_text(
            '#!/bin/sh\nif [ "$1" = "-c" ]; then exit 0; fi\n'
            f'touch "{marker}"\n{script_body}\n', encoding="utf-8")
        stub.chmod(0o755)
    return {"PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}"}


def test_shell_gate_stops_before_starting_python_when_off(box):
    path_env = _python_stubs(box, "exit 0")
    marker = box.root / "python-ran"
    payload = {"session_id": "s", "cwd": str(box.outside), "tool_name": "Grep",
               "tool_input": {"pattern": "x", "path": str(box.vault)}}
    box.run(payload, **path_env)
    assert marker.exists(), "sanity: with the nudge on, the wrapper hands over to Python"
    marker.unlink()
    box.run(payload, OSB_VAULT_NUDGE="0", **path_env)
    assert not marker.exists()


def test_shell_wrapper_exits_zero_when_python_crashes(box):
    path_env = _python_stubs(box, 'echo "boom" >&2\nexit 3')
    out = box.run({"session_id": "s", "cwd": str(box.outside), "tool_name": "Grep",
                   "tool_input": {"pattern": "x", "path": str(box.vault)}}, **path_env)
    assert out == ""


def test_malformed_input_exits_zero_and_prints_nothing(box):
    for raw in ("", "not json", "{", "[]", "null", '{"tool_name": "Bash"}',
                '{"tool_name": "Bash", "tool_input": "oops"}',
                '{"tool_name": "Grep", "tool_input": {"path": 7}, "session_id": "s"}',
                '{"tool_name": "Bash", "tool_input": {"command": 5}, "session_id": "s"}'):
        assert box.run(None, raw=raw).strip() == "", raw
        assert box.run(None, raw=raw, script=HOOK_PY).strip() == "", raw


def test_no_vault_configured_is_silent(box):
    out = box.call("Grep", {"pattern": "x", "path": str(box.vault)}, OBSIDIAN_VAULT_PATH="")
    assert not nudged(out)


def test_unwritable_state_folder_fails_open_and_silent(box):
    blocker = box.home / ".config"
    blocker.write_text("a file where the config folder should be", encoding="utf-8")
    assert not nudged(box.call("Grep", {"pattern": "x", "path": str(box.vault)}))


# -- output and wiring ---------------------------------------------------------

def test_reminder_names_both_routes_and_is_plain_ascii(box):
    out = box.call("Grep", {"pattern": "x", "path": str(box.vault)})
    text = json.loads(out)["hookSpecificOutput"]["additionalContext"]
    text.encode("ascii")
    for needle in ("_export/", ".trash/", "backup", "obsidian_search",
                   "obsidian_read_note", "vault_search.py", "uv run --directory"):
        assert needle in text, needle
    assert len(text) < 450
    assert out.encode("ascii")


def test_reminder_uses_the_plugin_root_when_set(box):
    out = box.call("Grep", {"pattern": "x", "path": str(box.vault)},
                   CLAUDE_PLUGIN_ROOT="/opt/osb")
    assert '--directory \\"/opt/osb\\"' in out


def test_hooks_json_wires_the_nudge_on_pre_tool_use_without_read():
    hooks = json.loads((REPO_ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    groups = [g for g in hooks["PreToolUse"]
              if any("vault-first-nudge.sh" in h["command"] for h in g["hooks"])]
    assert len(groups) == 1
    group = groups[0]
    assert group["matcher"] == "Grep|Glob|Bash"
    assert "Read" not in group["matcher"].split("|")
    hook = group["hooks"][0]
    assert hook["type"] == "command"
    assert 0 < hook["timeout"] <= 10
    rel = hook["command"].replace('"', "").replace("${CLAUDE_PLUGIN_ROOT}/", "")
    target = REPO_ROOT / rel
    assert target.is_file()
    assert os.access(target, os.X_OK)
    assert os.access(HOOK_PY, os.X_OK)


def test_the_scripts_parse():
    assert subprocess.run([BASH, "-n", str(HOOK_SH)]).returncode == 0
    assert subprocess.run([sys.executable, "-m", "py_compile", str(HOOK_PY)]).returncode == 0


def test_installer_registers_the_nudge_once_and_refreshes_a_moved_path():
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import setup_settings_hook as sh

    settings, action = sh.register_nudge({})
    assert action == "added"
    group = settings["hooks"]["PreToolUse"][0]
    assert group["matcher"] == "Grep|Glob|Bash"
    assert group["hooks"][0]["command"] == sh.NUDGE_CMD
    settings, action = sh.register_nudge(settings)
    assert action == "unchanged"
    assert len(settings["hooks"]["PreToolUse"]) == 1

    stale = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
        {"type": "command", "command": "/old/place/hooks/vault-first-nudge.sh"}]}]}}
    stale, action = sh.register_nudge(stale)
    assert action == "refreshed"
    assert stale["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == sh.NUDGE_CMD


def test_installer_keeps_other_pre_tool_use_hooks():
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import setup_settings_hook as sh

    other = {"matcher": "Bash", "hooks": [{"type": "command", "command": "/other/guard.sh"}]}
    settings, _ = sh.register_nudge({"hooks": {"PreToolUse": [other]}})
    assert settings["hooks"]["PreToolUse"][0] == other
    assert len(settings["hooks"]["PreToolUse"]) == 2
