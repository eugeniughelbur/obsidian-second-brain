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


# -- Bash writes: the write reminder --------------------------------------------
#
# validate-ai-first.sh runs only after Write, Edit and the other file tools, so
# a note written through the shell is never checked. The write reminder fires
# when a Bash call writes a markdown note the validator would check, and stays
# quiet where the validator skips (raw/, Logs/, boards, index.md ...).

def text_of(out: str) -> str:
    return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out.strip() else ""


def wrote(out: str) -> bool:
    return nudged(out) and "write-time check" in text_of(out)


def test_write_heredoc_into_a_note_folder_nudges(box):
    cmd = (f'cat > "{box.vault}/Tools/Hermes.md" <<\'EOF\'\n---\ntype: tool\n---\n'
           "# Hermes\nEOF")
    assert wrote(box.bash(cmd))


def test_write_through_a_shell_variable_and_a_loop_nudges(box):
    assert wrote(box.bash(f'V="{box.vault}"; cat > "$V/Tools/Codex.md" <<EOF\nx\nEOF',
                          session="var"))
    assert wrote(box.bash(f'for t in A B; do printf x > "{box.vault}/Tools/$t.md"; done',
                          session="loop"))
    assert wrote(box.bash(f'export V="{box.vault}" && echo x >> "$V/note.md"',
                          session="export"))


def test_write_by_a_shell_function_with_tmp_and_rename_nudges(box):
    # The shape an agent really used on 2026-12-10 to write four tool stubs:
    # a function that writes "$f.tmp" and renames it to "$f" = "$1.md".
    tools = box.vault / "Tools"
    tools.mkdir()
    cmd = (f'cd "{tools}"\n'
           'mk(){ f="$1.md"; [ -e "$f" ] && { echo "exists: $f"; return; }; '
           'cat > "$f.tmp" <<EOF\n---\ntype: tool\n---\n# $1\nEOF\n'
           'mv "$f.tmp" "$f"; echo "wrote $f"; }\n'
           'mk "Claude Code" "AI coding agent"\n')
    assert wrote(box.bash(cmd))


def test_write_append_tee_touch_and_relative_paths_nudge(box):
    assert wrote(box.bash(f'echo "- line" >> "{box.vault}/notes/idea.md"', session="a"))
    assert wrote(box.bash(f'printf x | tee -a "{box.vault}/note.md" >/dev/null', session="b"))
    assert wrote(box.bash(f'touch "{box.vault}/notes/new.md"', session="c"))
    assert wrote(box.bash("echo hi > notes/new.md", cwd=box.vault, session="d"))
    assert wrote(box.bash(f'cd "{box.vault}" && echo hi 2>&1 > notes/new.md', session="e"))


def test_write_copy_move_and_in_place_edits_nudge(box):
    src = box.outside / "draft.md"
    src.write_text("draft\n", encoding="utf-8")
    assert wrote(box.bash(f'cp "{src}" "{box.vault}/notes/"', session="cp"))
    assert wrote(box.bash(f'mv "{src}" "{box.vault}/notes/final.md"', session="mv"))
    assert wrote(box.bash(f'cp -t "{box.vault}/notes" "{src}"', session="cpt"))
    assert wrote(box.bash(f"sed -i '' 's/a/b/' \"{box.vault}/note.md\"", session="sed"))
    assert wrote(box.bash(f'perl -pi -e "s/a/b/" "{box.vault}/note.md"', session="perl"))


def test_write_to_paths_the_validator_skips_is_silent(box):
    raw = box.vault / "raw" / "articles"
    raw.mkdir(parents=True)
    # The /obsidian-ingest raw capture: write a .tmp sibling, then rename it.
    assert not nudged(box.bash(f'cat > "{raw}/a.md.tmp" <<EOF\nx\nEOF'))
    assert not nudged(box.bash(f'mv "{raw}/a.md.tmp" "{raw}/a.md"'))
    for rel in ("Logs/2026-12-10.md", "Boards/Board.md", "index.md", "Home.md",
                "_CLAUDE.md", "log.md", ".claude/commands/x.md", "templates/T.md",
                "_export/old.md", ".trash/old.md"):
        assert not nudged(box.bash(f'echo x >> "{box.vault}/{rel}"')), rel


def test_write_outside_the_vault_or_to_non_notes_is_silent(box):
    assert not nudged(box.bash(f'echo x > "{box.outside}/a.md"', cwd=box.vault))
    assert not nudged(box.bash("echo x > /dev/null 2>&1", cwd=box.vault))
    assert not nudged(box.bash(f'echo "{{}}" > "{box.vault}/.obsidian-semantic-index.json"'))
    assert not nudged(box.bash("echo x > notes/out.txt", cwd=box.vault))
    assert not nudged(box.bash(f'echo x > "{box.home}/My Vault backup/a.md"'))


def test_write_reads_and_scripts_are_silent(box):
    assert not nudged(box.bash(f"sed 's/a/b/' \"{box.vault}/note.md\""))
    assert not nudged(box.bash(f'cp "{box.vault}/note.md" "{box.outside}/copy.md"'))
    assert not nudged(box.bash(
        f'uv run --directory /x python scripts/check_notes.py --path "{box.vault}" --changed --fix'))
    assert not nudged(box.bash(f'echo "cat > {box.vault}/notes/x.md"'))


def test_write_heredoc_body_is_data_not_a_redirect(box):
    cmd = (f'cat > "{box.outside}/a.md" <<\'EOF\'\nsee > notes/x.md and >> note.md\nEOF\n'
           "echo done")
    assert not nudged(box.bash(cmd, cwd=box.vault))


def test_write_reminder_names_the_fix_and_is_plain_ascii(box):
    out = box.bash(f'echo x > "{box.vault}/notes/a.md"', CLAUDE_PLUGIN_ROOT="/opt/osb")
    text = text_of(out)
    text.encode("ascii")
    for needle in ("Write or Edit", "apply_patch in Codex", "validate-ai-first", "check_notes.py",
                   '--directory "/opt/osb"', str(box.vault)):
        assert needle in text, needle
    assert "_export/" not in text  # the search reminder is not added to a plain write


def test_write_and_search_in_one_command_give_both_reminders(box):
    text = text_of(box.bash(f'grep -r foo "{box.vault}" > "{box.vault}/notes/hits.md"'))
    assert "write-time check" in text and "_export/" in text


def test_write_reminder_has_its_own_cap(box):
    for _ in range(3):
        assert nudged(box.call("Grep", {"pattern": "x", "path": str(box.vault)}))
    results = [wrote(box.bash(f'echo x > "{box.vault}/notes/a.md"')) for _ in range(5)]
    assert results == [True, True, True, False, False]


def test_write_off_switches(box):
    cmd = f'echo x > "{box.vault}/notes/a.md"'
    assert not nudged(box.bash(cmd, OSB_VAULT_NUDGE="0"))
    assert not nudged(box.bash(cmd, OSB_VAULT_WRITE_NUDGE="0"))
    # The write switch leaves the search reminder on.
    assert nudged(box.bash(f'grep -r foo "{box.vault}"', OSB_VAULT_WRITE_NUDGE="0"))


def test_write_tools_themselves_are_never_nudged(box):
    for tool in ("Write", "Edit", "MultiEdit"):
        out = box.call(tool, {"file_path": str(box.vault / "notes" / "a.md"), "content": "x"},
                       cwd=box.vault)
        assert not nudged(out), tool
