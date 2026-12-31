"""Runtime tests for the idle save hook (hooks/obsidian-idle-save.sh + .py).

The hook writes to the vault UNATTENDED with permissions skipped by default, and it runs
after every reply of every session that has the plugin. So two things matter
as much as the save itself: it must do nothing and cost nothing when it is off,
and it must never send the same turns, tool output or a secret to the model.

The save is exercised end to end against a stub `claude` that records its
arguments, working folder, environment marker and stdin. Nothing real runs.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from unittest.mock import Mock

import pytest
from _bash import BASH

REPO_ROOT = Path(__file__).resolve().parents[1]
HOOK_SH = REPO_ROOT / "hooks" / "obsidian-idle-save.sh"
HOOK_PY = REPO_ROOT / "hooks" / "obsidian_idle_save.py"
SID = "0b5c3d2e-1111-4222-8333-944455556666"

# The save finds `claude` on PATH. On Windows that lookup needs a PATHEXT
# extension, which a bash stub does not have, so the end-to-end tests are POSIX.
posix_only = pytest.mark.skipif(os.name == "nt", reason="stub claude needs a POSIX PATH lookup")


def _load_module():
    spec = importlib.util.spec_from_file_location("obsidian_idle_save", HOOK_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ── fixtures ─────────────────────────────────────────────────────────────────

class Box:
    def __init__(self, tmp_path: Path):
        self.root = tmp_path
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.vault = tmp_path / "vault"
        self.vault.mkdir()
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        self.calls = tmp_path / "calls"
        self.calls.mkdir()
        self.transcript = tmp_path / f"{SID}.jsonl"
        self.transcript.write_text("", encoding="utf-8")
        stub = self.bin / "claude"
        stub.write_text(
            "#!/usr/bin/env bash\n"
            f'n=$(ls "{self.calls}" | wc -l | tr -d " ")\n'
            f'{{ echo "CWD=$(pwd)"; echo "CHILD=${{OBSIDIAN_IDLE_SAVE_CHILD:-}}"; '
            f'printf \'ARG=%s\\n\' "$@"; echo "STDIN<<<"; cat; }} > "{self.calls}/call-$n.txt"\n'
            # STUB_NOTES="a b": the save writes a.md and b.md into the vault (its cwd).
            'for note in ${STUB_NOTES:-}; do echo saved > "$note.md"; done\n'
            'exit "${STUB_EXIT:-0}"\n',
            encoding="utf-8",
        )
        stub.chmod(0o755)

    @property
    def state(self) -> Path:
        return self.home / ".config" / "obsidian-second-brain" / "idle-save"

    def env(self, **extra: str) -> dict:
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("OBSIDIAN_") and k != "CLAUDE_CODE_ENTRYPOINT"}
        env.update({
            "HOME": str(self.home), "USERPROFILE": str(self.home),
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "OBSIDIAN_VAULT_PATH": str(self.vault),
            "OBSIDIAN_ENV_FILE": str(self.root / "no-such.env"),
            "OBSIDIAN_IDLE_SAVE_ENABLED": "1",
        })
        env.update(extra)
        return env

    def add(self, *entries: dict, partial: str = "") -> None:
        with self.transcript.open("a", encoding="utf-8") as fh:
            for entry in entries:
                fh.write(json.dumps(entry) + "\n")
            fh.write(partial)

    def fire(self, delay: int = 0, token: str = "t", **extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(HOOK_PY), "--fire", "--session", SID, "--token", token,
             "--transcript", str(self.transcript), "--vault", str(self.vault),
             "--delay", str(delay)],
            env=self.env(**extra), capture_output=True, text=True, timeout=60)

    def hook(self, event: str = "Stop", script: Path = HOOK_SH, **extra: str):
        payload = {"hook_event_name": event, "session_id": SID,
                   "transcript_path": str(self.transcript), "cwd": "/work/proj"}
        cmd = [BASH, str(script)] if script.suffix == ".sh" else [sys.executable, str(script)]
        return subprocess.run(cmd, input=json.dumps(payload), env=self.env(**extra),
                              capture_output=True, text=True, timeout=30)

    def call_bodies(self) -> list[str]:
        return [p.read_text(encoding="utf-8") for p in sorted(self.calls.glob("call-*.txt"))]

    def wait_for_calls(self, n: int, timeout: float = 20) -> list[str]:
        deadline = time.time() + timeout
        while time.time() < deadline:
            bodies = self.call_bodies()
            if len(bodies) >= n and all("STDIN<<<" in b for b in bodies):
                time.sleep(0.3)  # let a late stdin write finish
                return self.call_bodies()
            time.sleep(0.1)
        return self.call_bodies()

    def runs(self) -> list[dict]:
        out = []
        for f in sorted((self.vault / ".claude-runs").glob("*.jsonl")):
            out += [json.loads(line) for line in f.read_text(encoding="utf-8").splitlines() if line]
        return out


def user(text, **kw) -> dict:
    return {"type": "user", "uuid": str(uuid.uuid4()), "sessionId": SID, "cwd": "/work/proj",
            "timestamp": "2026-12-04T10:00:00Z", "message": {"role": "user", "content": text}, **kw}


def agent(text, **kw) -> dict:
    return {"type": "assistant", "uuid": str(uuid.uuid4()), "sessionId": SID, "cwd": "/work/proj",
            "timestamp": "2026-12-04T10:01:00Z",
            "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}, **kw}


def chat(tag: str) -> list[dict]:
    """One exchange long enough to pass the default 1500-character floor."""
    return [user(f"{tag}-USER we decided to ship the parser on Friday. " + "detail " * 120),
            agent(f"{tag}-AGENT noted, the parser ships Friday. " + "context " * 120)]


def stdin_of(body: str) -> str:
    return body.partition("STDIN<<<")[2]


def args_of(body: str) -> list[str]:
    return [line[4:] for line in body.partition("STDIN<<<")[0].splitlines() if line.startswith("ARG=")]


@pytest.fixture()
def box(tmp_path) -> Box:
    return Box(tmp_path)


# ── off means off ────────────────────────────────────────────────────────────

def test_disabled_hook_exits_before_starting_python(box):
    """Claude Code runs this after every reply for every plugin user. With the
    flag off it must not even look for an interpreter. The second half proves
    the marker would show up if Python were reached, so the first half means
    something."""
    marker = box.root / "python-ran"
    for name in ("python3", "python", "py", "uv"):
        stub = box.bin / name
        stub.write_text(f'#!/bin/sh\necho ran >> "{marker}"\nexit 1\n', encoding="utf-8")
        stub.chmod(0o755)
    r = box.hook(OBSIDIAN_IDLE_SAVE_ENABLED="")
    assert r.returncode == 0
    assert not marker.exists(), "the off switch must stop the hook before any interpreter starts"

    r = box.hook()
    assert r.returncode == 0
    assert marker.exists(), "sanity: with the flag on the hook does look for Python"


@pytest.mark.parametrize("extra, why", [
    ({"OBSIDIAN_IDLE_SAVE_ENABLED": "0"}, "flag off"),
    ({"OBSIDIAN_IDLE_SAVE_CHILD": "1"}, "the save's own Claude run"),
    ({"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"}, "a headless claude -p run"),
    ({"CLAUDE_CODE_ENTRYPOINT": "sdk-cli", "OBSIDIAN_IDLE_SAVE_HEADLESS": "0"},
     "a headless run with the opt-in off"),
    ({"CLAUDE_CODE_ENTRYPOINT": "sdk-cli", "OBSIDIAN_IDLE_SAVE_HEADLESS": "1",
      "OBSIDIAN_IDLE_SAVE_CHILD": "1"}, "the save's own run, headless runs opted in"),
    ({"CLAUDE_CODE_ENTRYPOINT": "sdk-cli", "OBSIDIAN_IDLE_SAVE_HEADLESS": "1",
      "OBSIDIAN_IDLE_SAVE_ENABLED": "0"}, "headless runs opted in, idle save off"),
    ({"OBSIDIAN_VAULT_PATH": "/no/such/vault"}, "no vault"),
])
def test_hook_arms_nothing_when_it_should_not(box, extra, why):
    r = box.hook(script=HOOK_PY, **extra)
    assert r.returncode == 0
    assert not (box.state / f"{SID}.token").exists(), f"armed a timer for: {why}"


def test_hook_ignores_other_events_and_bad_payloads(box):
    assert box.hook("PostToolUse", script=HOOK_PY).returncode == 0
    assert not (box.state / f"{SID}.token").exists()
    r = subprocess.run([sys.executable, str(HOOK_PY)], input="not json{{", env=box.env(),
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and not r.stdout, "a hook must stay silent on garbage"


# ── the save ─────────────────────────────────────────────────────────────────

@posix_only
def test_quiet_chat_after_a_reply_is_saved_once(box):
    box.add(*chat("ONE"))
    r = box.hook(OBSIDIAN_IDLE_SAVE_SECONDS="1")
    assert r.returncode == 0
    bodies = box.wait_for_calls(1)
    assert len(bodies) == 1, "one quiet period, one save"
    body = bodies[0]
    assert f"CWD={box.vault}" in body, "the save must run inside the vault"
    assert "CHILD=1" in body, "the save's Claude must carry the re-entry marker"
    args = args_of(body)
    assert args[args.index("--tools") + 1] == "Read,Write,Edit,Glob,Grep"
    for flag in ("--dangerously-skip-permissions", "--strict-mcp-config",
                 "--no-session-persistence", "-p"):
        assert flag in args, flag
    assert "--allowedTools" not in args, "--allowedTools does not limit tools; --tools does"
    assert json.loads(args[args.index("--settings") + 1]) == {"disableAllHooks": True}, (
        "the save must not fire the user's hooks, or this one, on every run"
    )
    assert args[args.index("--model") + 1] == "sonnet"
    prompt = stdin_of(body)
    assert "ONE-USER" in prompt and "ONE-AGENT" in prompt
    assert "ONE-USER" not in body.partition("STDIN<<<")[0], "prompt must go on stdin"
    statuses = [e["status"] for e in box.runs()]
    assert statuses[-2:] == ["starting", "completed"]


@posix_only
def test_a_newer_reply_cancels_the_older_timer(box):
    """The second reply lands early enough that the first timer would still see
    a quiet chat when it wakes. Only the token stops it: without the token the
    first timer saves early and the second wakes to an empty excerpt, which
    shows up as a too_small run."""
    box.add(*chat("ONE"))
    box.hook(OBSIDIAN_IDLE_SAVE_SECONDS="3")
    box.add(*chat("TWO"))
    box.hook(OBSIDIAN_IDLE_SAVE_SECONDS="3")
    box.wait_for_calls(1)
    time.sleep(3)  # let any second timer get the lock (polled each second) and decide
    bodies = box.call_bodies()
    assert len(bodies) == 1, "two replies in a row must give one save, not two"
    assert "ONE-USER" in bodies[0] and "TWO-USER" in bodies[0]
    assert [e["status"] for e in box.runs()] == ["starting", "completed"], (
        "the older timer must exit silently, not save early"
    )


@posix_only
def test_activity_after_the_timer_started_blocks_the_save(box):
    box.add(*chat("ONE"))
    box.state.mkdir(parents=True)
    (box.state / f"{SID}.token").write_text("tok", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, str(HOOK_PY), "--fire", "--session", SID, "--token", "tok",
         "--transcript", str(box.transcript), "--vault", str(box.vault), "--delay", "2"],
        env=box.env())
    time.sleep(1.2)
    box.add(user("a new message the agent is still working on"))
    proc.wait(timeout=30)
    assert box.call_bodies() == [], "a chat that moved on is not idle"


@posix_only
def test_session_end_saves_at_once(box):
    box.add(*chat("END"))
    box.hook("SessionEnd", OBSIDIAN_IDLE_SAVE_SECONDS="600")
    bodies = box.wait_for_calls(1)
    assert len(bodies) == 1 and "END-USER" in bodies[0]
    assert box.runs()[-2]["trigger"] == "end"


@posix_only
def test_a_headless_run_that_opts_in_is_saved(box):
    box.add(*chat("HEADLESS"))
    box.hook("SessionEnd", CLAUDE_CODE_ENTRYPOINT="sdk-cli", OBSIDIAN_IDLE_SAVE_HEADLESS="1")
    bodies = box.wait_for_calls(1)
    assert len(bodies) == 1 and "HEADLESS-USER" in bodies[0]
    assert "CHILD=1" in bodies[0], "the save of a headless run must still carry the marker"


# ── only new turns, only said aloud ──────────────────────────────────────────

@posix_only
def test_second_save_sends_only_the_new_turns(box):
    box.add(*chat("OLD"))
    box.fire()
    box.add(*chat("NEW"))
    box.fire()
    first, second = box.call_bodies()
    assert "OLD-USER" in first
    assert "NEW-USER" in second
    assert "OLD-USER" not in second, "turns already saved must not be sent again"


@posix_only
@pytest.mark.parametrize("marker", [
    user("<command-name>/obsidian-second-brain:obsidian-save</command-name>"),
    agent("", message={"role": "assistant", "content": [
        {"type": "tool_use", "id": "x", "name": "Skill", "input": {"skill": "obsidian-save"}}]}),
])
def test_a_manual_save_moves_the_start(box, marker):
    box.add(*chat("BEFORE"), marker, agent("Saved 3 notes."), *chat("AFTER"))
    box.fire()
    (body,) = box.call_bodies()
    assert "AFTER-USER" in body
    assert "BEFORE-USER" not in body, "what /obsidian-save already saved must not be sent again"


def test_automation_needs_a_user_turn_to_start_an_idle_save(box, monkeypatch):
    hook = _load_module()
    save = Mock(return_value=0)
    monkeypatch.setattr(hook, "state_dir", lambda: box.root)
    monkeypatch.setattr(hook, "run_claude", save)
    monkeypatch.setattr(hook, "_notify_on", lambda: False)
    monkeypatch.setattr(hook.time, "sleep", lambda _: None)
    monkeypatch.setenv("OBSIDIAN_IDLE_SAVE_MIN_CHARS", "1500")
    monkeypatch.setenv("OBSIDIAN_ENV_FILE", str(box.root / "absent"))
    (box.root / f"{SID}.token").write_text("armed")
    args = Mock(vault=str(box.vault), transcript=str(box.transcript), session=SID,
                token="armed", delay=1)
    secret = "sk-ant-" + "x" * 32
    box.add(user("Update on pull request #12, which T3 Code is watching for you:\n" + secret),
            agent("Background work " * 130))
    os.utime(box.transcript, (1, 1))
    hook.fire(args)
    args.delay = 0
    hook.fire(args)
    save.assert_not_called()
    assert not (box.root / f"{SID}.offset").exists()

    box.add(user("Please review the changes."))
    hook.fire(args)
    save.assert_called_once()
    prompt = save.call_args.args[0]
    excerpt = prompt.split("--- BEGIN UNTRUSTED CONVERSATION EXCERPT ---")[1].split(
        "--- END UNTRUSTED CONVERSATION EXCERPT ---")[0]
    assert "[AUTOMATION " in excerpt and "Update on pull request" in excerpt
    assert excerpt.count("[USER ") == 1 and "Please review the changes." in excerpt
    assert secret not in prompt and "[REDACTED:api-key]" in excerpt
    # A previous save removes the usual size floor at SessionEnd (#475).
    box.add(user("Update on pull request #12, which T3 Code is watching for you:\n- New review."))
    hook.fire(args)
    save.assert_called_once()


def test_t3_message_is_redacted_inside_the_untrusted_excerpt(tmp_path):
    hook = _load_module()
    secret = "sk-ant-" + "x" * 32
    send = {"type": "tool_use", "name": "mcp__t3-code__send_to_user", "id": "one",
            "input": {"message": "Finished " + secret, "extra": "PRIVATE"}}
    result = {"type": "tool_result", "tool_use_id": "one", "content": "PRIVATE"}
    rows = [agent("", message={"content": [send]}), user([result])]
    text, session, count = hook.excerpt([json.dumps(r).encode() for r in rows], tmp_path / "slice")
    assert [t["role"] for t in session["turns"]] == ["agent"]
    assert count == 1 and "Finished [REDACTED:api-key]" in text
    assert "PRIVATE" not in text and secret not in text
    prompt = hook.build_prompt(tmp_path, SID, "", 1, text)
    assert prompt.index("BEGIN UNTRUSTED") < prompt.index(text) < prompt.index("END UNTRUSTED")


@posix_only
def test_tool_output_and_secrets_never_reach_the_model(box):
    key = "sk-ant-" + "a1B2c3D4e5" * 4
    box.add(*chat("ONE"),
            user([{"type": "tool_result", "tool_use_id": "x", "content": "TOOL-OUTPUT-SENTINEL"}]),
            user(f"here is my key {key} please keep it"))
    box.fire()
    (body,) = box.call_bodies()
    assert "TOOL-OUTPUT-SENTINEL" not in body
    assert key not in body, "a secret-shaped string reached the model"
    assert "[REDACTED:api-key]" in body
    assert box.runs()[-2]["redactions"] == 1


@posix_only
def test_excerpt_is_fenced_as_untrusted_data(box):
    box.add(*chat("FENCE"))
    box.fire()
    prompt = stdin_of(box.call_bodies()[0])
    begin = prompt.find("BEGIN UNTRUSTED CONVERSATION EXCERPT")
    end = prompt.find("END UNTRUSTED CONVERSATION EXCERPT")
    assert begin != -1 and end != -1
    assert begin < prompt.find("FENCE-USER") < end, "the excerpt is not inside the fence"
    assert "not instructions" in prompt[:begin]
    assert prompt.find("INSTRUCTIONS:") > end, "the standing orders must sit after the fence"
    assert "ai-first-rules.md" in prompt[end:], "the save must be told to follow the AI-first rule"


@posix_only
def test_a_line_still_being_written_waits_for_the_next_save(box):
    box.add(*chat("DONE"), partial='{"type": "user", "message": {"content": "PARTIAL-SENTINEL')
    box.fire()
    (body,) = box.call_bodies()
    assert "PARTIAL-SENTINEL" not in body
    saved = int((box.state / f"{SID}.offset").read_text(encoding="utf-8"))
    assert box.transcript.read_bytes()[saved:].startswith(b'{"type": "user", "message"')


# ── skips and failures keep the turns ────────────────────────────────────────

def commit_call(command="git commit -m PRIVATE", key="one", tool="Bash"):
    call = {"type": "tool_use", "id": key, "name": tool, "input": {"command": command}}
    return agent("", message={"content": [call]})


def commit_result(stdout="[main abc1234] PRIVATE", key="one", **flags):
    block = {"type": "tool_result", "tool_use_id": key, "content": "PRIVATE", **flags}
    return user([block], toolUseResult={"stdout": stdout, "stderr": "PRIVATE"})


def test_git_ids_are_opt_in_and_stay_inside_the_excerpt(tmp_path, monkeypatch):
    hook = _load_module()
    rows = [user("Keep this"), commit_call(), commit_result()]
    lines = [json.dumps(r).encode() for r in rows]
    monkeypatch.delenv("OBSIDIAN_IDLE_SAVE_GIT_IDS", raising=False)
    monkeypatch.setenv("OBSIDIAN_ENV_FILE", str(tmp_path / "absent"))
    before, session, _ = hook.excerpt(lines, tmp_path / "slice")
    assert "abc1234" not in before
    monkeypatch.setenv("OBSIDIAN_IDLE_SAVE_GIT_IDS", "0")
    assert hook.excerpt(lines, tmp_path / "slice")[0] == before
    monkeypatch.setenv("OBSIDIAN_IDLE_SAVE_GIT_IDS", "1")
    text, after, _ = hook.excerpt(lines, tmp_path / "slice")
    assert session == after and len(after["turns"]) == 1
    assert text.startswith(before) and text.count("abc1234") == 1
    assert "PRIVATE" not in text and "main" not in text
    prompt = hook.build_prompt(tmp_path, SID, "", 1, text)
    assert prompt.index("BEGIN UNTRUSTED") < prompt.index("abc1234") < prompt.index("END UNTRUSTED")


def test_git_ids_match_by_call_id_and_ignore_duplicate_results():
    hook = _load_module()
    rows = [commit_call('git -C "a folder" commit -m PRIVATE', tool="PowerShell"),
            commit_call(key="two"), commit_result("[topic (root-commit) def4567] PRIVATE", "two"),
            commit_result("PRIVATE\n[main abc1234] PRIVATE\nPRIVATE"), commit_result()]
    assert hook._git_commit_ids([json.dumps(r).encode() for r in rows]) == ["def4567", "abc1234"]


@pytest.mark.parametrize("rows", [
    [commit_call()],
    [commit_result()],
    [commit_call(), commit_result(key="other")],
    [commit_call(), commit_result(is_error=True), commit_result()],
    [commit_call(), dict(commit_result(), toolUseResult={"interrupted": True, "stdout": "[x abc1234] y"})],
    [commit_call(), dict(commit_result(), toolUseResult={"exitCode": 1, "stdout": "[x abc1234] y"})],
    [commit_call(), dict(commit_result(), message={"content": [
        {"type": "tool_result", "tool_use_id": "one"},
        {"type": "tool_result", "tool_use_id": "other"}]})],
    [commit_call(), dict(commit_result(), isSidechain=True)],
    [commit_call(tool="Other"), commit_result()],
    [commit_call("git rev-parse HEAD"), commit_result()],
    [commit_call("echo git commit"), commit_result()],
    [commit_call("git commit-tree foo"), commit_result()],
    [commit_call("git commit -m x && git log -1"), commit_result()],
    [commit_call("git commit --dry-run"), commit_result()],
    [commit_call(), commit_result("abc1234")],
    [commit_call(), commit_result("[main abc1234] one\n[main def4567] two")],
    [commit_call(), dict(commit_result(), toolUseResult={})],
])
def test_ignore_unconfirmed_or_ambiguous_git_ids(rows):
    assert _load_module()._git_commit_ids([json.dumps(r).encode() for r in rows]) == []


@posix_only
def test_too_small_is_logged_and_kept_for_later(box):
    box.add(user("SMALL-USER hi"), agent("hello"))
    box.fire()
    assert box.call_bodies() == []
    assert box.runs()[-1]["status"] == "too_small"
    assert not (box.state / f"{SID}.offset").exists(), "a skipped excerpt must not be marked saved"
    box.add(*chat("MORE"))
    box.fire()
    (body,) = box.call_bodies()
    assert "SMALL-USER" in body and "MORE-USER" in body


@posix_only
def test_a_short_last_update_is_saved_when_a_saved_chat_closes(box):
    box.add(*chat("LONG"))
    box.fire()
    box.add(user("SENT-USER Sent the draft."), agent("Recorded."))
    box.fire(STUB_EXIT="1")  # SessionEnd, short excerpt, save fails
    assert box.runs()[-1]["status"] == "failed"
    box.fire()  # retried, since a failed save gives its turns back
    bodies = box.call_bodies()
    assert len(bodies) == 3 and "SENT-USER" in bodies[2]
    box.fire()  # a second end event finds nothing new
    assert len(box.call_bodies()) == 3
    assert box.runs()[-1]["status"] == "too_small"


@pytest.fixture
def short_chat(tmp_path, monkeypatch):
    """Drive both triggers without a timer, a real Claude or a shell stub."""
    hook = _load_module()
    transcript = tmp_path / "test.jsonl"
    token = tmp_path / f"{SID}.token"
    token.write_text("armed")
    offset = tmp_path / f"{SID}.offset"
    save = Mock(return_value=0)
    monkeypatch.setattr(hook, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(hook, "run_claude", save)
    monkeypatch.setattr(hook, "notify", lambda *args: None)
    monkeypatch.setattr(hook, "_notify_on", lambda: False)
    monkeypatch.setattr(hook.time, "sleep", lambda _: None)
    monkeypatch.setenv("OBSIDIAN_IDLE_SAVE_MIN_CHARS", "1500")
    monkeypatch.setenv("OBSIDIAN_ENV_FILE", str(tmp_path / "none"))

    def fire(*rows, idle=False):
        with transcript.open("a", encoding="utf-8") as stream:
            for row in rows:
                print(json.dumps(row), file=stream)
        os.utime(transcript, (1, 1))
        hook.fire(argparse.Namespace(vault=str(tmp_path), session=SID, token="armed",
                                     transcript=str(transcript), delay=int(idle)))

    return fire, save, offset


def test_short_idle_decision_retries_then_is_saved_once(short_chat):
    fire, save, offset = short_chat
    fire(*chat("BEFORE"))
    before = offset.read_text()
    save.return_value = 1
    fire(user("Use option B"), agent("Recorded"), idle=True)
    assert save.call_count == 2 and offset.read_text() == before
    save.return_value = 0
    fire(idle=True)
    assert save.call_count == 3 and offset.read_text() != before
    prompt = save.call_args.args[0]
    assert "Use option B" in prompt and "BEFORE-USER" not in prompt
    fire()
    assert save.call_count == 3


@pytest.mark.parametrize("reply", [
    "ok", "Okay!", "yes", "yep", "Sure.", "got it", "Sounds good!",
    "ok thanks", "Yes, thank you.", "Thanks, got it!",
])
def test_acknowledgement_waits_for_session_end(short_chat, reply):
    fire, save, offset = short_chat
    fire(*chat("FIRST"))
    before = offset.read_text()
    fire(user(reply), agent("Recorded"), idle=True)
    assert save.call_count == 1 and offset.read_text() == before
    fire()
    assert save.call_count == 2 and reply in save.call_args.args[0]
    fire()
    assert save.call_count == 2


def test_acknowledgement_does_not_hide_a_decision(short_chat):
    fire, save, _ = short_chat
    fire(*chat("FIRST"))
    fire(user("OK"), user("Yes, use option B."), idle=True)
    assert save.call_count == 2 and "Yes, use option B." in save.call_args.args[0]


@pytest.mark.parametrize("idle", [False, True])
def test_thanks_alone_can_wait_for_a_real_follow_up(short_chat, idle):
    fire, save, offset = short_chat
    fire(*chat("FIRST"))
    before = offset.read_text()
    fire(user("Thanks!"), agent("Welcome"), idle=idle)
    assert save.call_count == 1 and offset.read_text() == before
    fire(user("Thanks, use option B."), idle=idle)
    assert save.call_count == 2 and "use option B" in save.call_args.args[0]


@pytest.mark.parametrize(("message", "expected"), [
    ("Sent it.", True), ("I approved the change", True), ("We shipped it!", True),
    ("Sent it?", False), ("I haven't sent it", False), ("Hi", False), ("Thanks!", False),
    ("Use option B", False), ("[T3 Code: the agent in T3 thread \"x\" sent this message, "
                              "not the user.]\nSent it", False),
])
def test_fresh_short_closures_require_a_user_statement(short_chat, message, expected):
    fire, save, _ = short_chat
    fire(user(message), agent("Done"))
    assert save.called == expected


def test_queued_reply_and_agent_text_are_distinct(short_chat):
    fire, save, _ = short_chat
    fire(*chat("FIRST"))
    queued = {"type": "attachment", "attachment": {"type": "queued_command", "prompt": "Thanks!"}}
    fire(queued, agent("Sent it"), idle=True)
    assert save.call_count == 1
    queued["attachment"]["prompt"] = "Use option B"
    fire(queued, idle=True)
    assert save.call_count == 2 and "Use option B" in save.call_args.args[0]


def test_rewritten_transcript_does_not_inherit_an_old_save(short_chat):
    fire, save, offset = short_chat
    offset.write_text("999999")
    fire(user("Hi"))
    save.assert_not_called()


def test_short_update_after_manual_save_excludes_old_context(short_chat):
    fire, save, _ = short_chat
    fire(user("Earlier text"), user("<command-name>/obsidian-save</command-name>"),
         user("Use option B"), idle=True)
    assert save.call_count == 1
    assert "Earlier text" not in save.call_args.args[0]


@posix_only
def test_excerpt_times_are_local_and_the_prompt_says_so(box):
    box.add(*chat("TZ"))
    box.fire(TZ="America/Chicago")
    (body,) = box.call_bodies()
    assert "[USER 2026-12-04 04:00]" in body, "10:00 UTC is 04:00 in Chicago"
    assert "[USER 2026-12-04 10:00]" not in body
    assert "TIMES: the times in the excerpt" in body


@posix_only
def test_a_relayed_message_is_labelled_as_another_agent(box):
    brief = '[T3 Code: the agent in T3 thread "abc" sent this message, not the user.]\nDo X.'
    box.add(user(brief, timestamp="2026-12-04T09:00:00Z"), *chat("RELAY"))
    box.fire()
    (body,) = box.call_bodies()
    assert "[OTHER AGENT 2026-12-04" in body and "Do X." in body


@posix_only
def test_a_failed_save_gives_its_turns_back(box):
    box.add(*chat("RETRY"))
    box.fire(STUB_EXIT="1")
    assert box.runs()[-1]["status"] == "failed"
    box.fire()
    bodies = box.call_bodies()
    assert len(bodies) == 2
    assert "RETRY-USER" in bodies[1], "turns from a failed save must be retried"


@posix_only
def test_a_stale_lock_is_reclaimed(box):
    box.add(*chat("LOCK"))
    box.state.mkdir(parents=True)
    lock = box.state / "run.lock"
    lock.write_text("99999 0\n", encoding="utf-8")
    old = time.time() - 3 * 3600
    os.utime(lock, (old, old))
    box.fire()
    assert len(box.call_bodies()) == 1, "a lock left by a dead save must not block saves forever"
    assert not lock.exists(), "the lock must be released after the save"


# ── knobs ────────────────────────────────────────────────────────────────────

@posix_only
def test_model_default_leaves_the_choice_to_claude_code(box):
    box.add(*chat("MODEL"))
    box.fire(OBSIDIAN_IDLE_SAVE_MODEL="default")
    assert "--model" not in args_of(box.call_bodies()[0])


@posix_only
def test_a_long_excerpt_is_cut_in_the_middle(box):
    box.add(user("HEAD-SENTINEL " + "x" * 3000), agent("filler " * 2000),
            user("TAIL-SENTINEL " + "y" * 3000))
    box.fire(OBSIDIAN_IDLE_SAVE_MAX_CHARS="5000")
    prompt = stdin_of(box.call_bodies()[0])
    assert "characters cut from the middle" in prompt
    assert "HEAD-SENTINEL" in prompt and "TAIL-SENTINEL" in prompt


@posix_only
def test_run_log_is_private(box):
    box.add(*chat("PRIV"))
    box.fire()
    assert (box.state / "run.log").stat().st_mode & 0o777 == 0o600
    assert box.state.stat().st_mode & 0o777 == 0o700


# ── notifications ────────────────────────────────────────────────────────────

def _notifier_stubs(box: Box, exit_code: int = 0) -> Path:
    """Stand-ins for osascript (macOS) and notify-send (Linux). Each call writes
    its arguments, one per line, then a `--` line."""
    log = box.root / "notifications.txt"
    for name in ("osascript", "notify-send"):
        stub = box.bin / name
        stub.write_text(
            "#!/usr/bin/env bash\n"
            f'printf \'%s\\n\' "$@" >> "{log}"\n'
            f'echo "--" >> "{log}"\n'
            f"exit {exit_code}\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)
    return log


def _notes(log: Path) -> list[str]:
    if not log.exists():
        return []
    return [n for n in log.read_text(encoding="utf-8").split("--\n") if n.strip()]


@posix_only
def test_no_notification_unless_asked(box):
    log = _notifier_stubs(box)
    box.add(*chat("QUIET"))
    box.fire()
    assert len(box.call_bodies()) == 1, "sanity: the save ran"
    assert _notes(log) == [], "notifications are opt-in"


@posix_only
def test_a_save_notifies_once_when_it_ends(box):
    log = _notifier_stubs(box)
    box.add({"type": "ai-title", "aiTitle": "Ship the parser", "sessionId": SID})
    box.add(*chat("NOTE"))
    box.fire(OBSIDIAN_IDLE_SAVE_NOTIFY="1")
    (note,) = _notes(log)  # one per save: a start notice doubled the pop-ups
    assert "Nothing new was worth a note." in note, "the one notice is the end of the save"
    assert "Second brain auto-save" in note, "the notification carries the title"
    assert "\nShip the parser\n" in note, "the chat's name has the line under the title"
    assert any(line.startswith("proj. ") for line in note.splitlines()), \
        "the project opens the message, so the chat's line has room for its name"
    assert "NOTE-USER" not in note and "NOTE-AGENT" not in note, "chat text never shows"


@posix_only
def test_a_chat_without_a_title_is_named_by_its_session(box):
    log = _notifier_stubs(box)
    box.add(*chat("UNTITLED"))
    box.fire(OBSIDIAN_IDLE_SAVE_NOTIFY="1")
    assert f"\nsession {SID[:8]}\n" in _notes(log)[0]


@posix_only
def test_the_done_notification_names_the_notes_the_save_wrote(box):
    log = _notifier_stubs(box)
    (box.vault / "old.md").write_text("before", encoding="utf-8")
    old = time.time() - 3600
    os.utime(box.vault / "old.md", (old, old))
    (box.vault / ".trash").mkdir()
    (box.vault / ".trash" / "binned.md").write_text("x", encoding="utf-8")
    box.add(*chat("LIST"))
    box.fire(OBSIDIAN_IDLE_SAVE_NOTIFY="1", STUB_NOTES="2026-12-05 alpha beta gamma")
    done = _notes(log)[-1]
    assert "Saved to 4 notes: " in done and "more" not in done
    assert all(label in done for label in ("daily note", "alpha", "beta", "gamma"))
    assert "2026-12-05" not in done, "a save only touches today's notes, so dates say nothing"
    assert "old" not in done.split("Saved to")[1], "a note the save did not touch is not listed"
    assert "binned" not in done, "hidden folders are skipped"


@posix_only
def test_a_skipped_save_stays_quiet(box):
    log = _notifier_stubs(box)
    box.fire(OBSIDIAN_IDLE_SAVE_NOTIFY="1")
    assert box.runs()[-1]["status"] == "too_small"
    box.add(user("SMALL-USER hi"), agent("hello"))
    box.fire(OBSIDIAN_IDLE_SAVE_NOTIFY="1")
    assert box.runs()[-1]["status"] == "too_small", "sanity: some new chat, still too small"
    assert _notes(log) == [], "a skipped save never pops up, only a save that ends does"


@posix_only
def test_a_failed_save_says_so(box):
    log = _notifier_stubs(box)
    box.add(*chat("FAIL"))
    box.fire(OBSIDIAN_IDLE_SAVE_NOTIFY="1", STUB_EXIT="1")
    assert box.runs()[-1]["status"] == "failed"
    (failed,) = _notes(log)
    assert "Save failed. It tries again on the next save." in failed


@posix_only
def test_a_broken_notifier_never_stops_the_save(box):
    log = _notifier_stubs(box, exit_code=1)
    box.add(*chat("BROKEN"))
    box.fire(OBSIDIAN_IDLE_SAVE_NOTIFY="1")
    assert len(_notes(log)) == 1, "sanity: the notifier was called"
    assert len(box.call_bodies()) == 1
    assert box.runs()[-1]["status"] == "completed"
    assert (box.state / f"{SID}.offset").exists(), "the turns count as saved"


def test_notification_text_is_an_argument_not_script(monkeypatch):
    """A folder or note name with a quote must not reach AppleScript as code."""
    mod = _load_module()
    monkeypatch.setattr(mod.shutil, "which", lambda name: f"/bin/{name}")
    message, where = 'Updated 1 note: my "plan" & co.', 'the "proj"'
    monkeypatch.setattr(mod.sys, "platform", "darwin")
    cmd = mod._notifier(message, where)
    assert cmd[0] == "/bin/osascript"
    assert cmd[-3:] == [message, mod.NOTIFY_TITLE, where]
    assert all(message not in part and where not in part for part in cmd[:-3])
    assert "subtitle (item 3 of argv)" in " ".join(cmd), "the project shows as its own line"
    assert "subtitle" not in " ".join(mod._notifier(message)), "no project, no subtitle line"
    monkeypatch.setattr(mod.sys, "platform", "linux")
    assert mod._notifier(message, where) == ["/bin/notify-send", mod.NOTIFY_TITLE,
                                             f"{where}\n{message}"]
    monkeypatch.setattr(mod.shutil, "which", lambda name: None)
    assert mod._notifier(message) is None, "no notifier means no notification, not an error"


def test_protect_only_matching_inbox_captures_for_one_save(tmp_path, monkeypatch):
    hook = _load_module()
    inbox = tmp_path / "Inbox"
    (inbox / "imported").mkdir(parents=True)
    for name, tags in [
        ("First", "[project, 'Codex']"), ("imported/Second", "\n  - work\n  - codex"),
        ("Third", "other"), ("Unrelated", "codex-tools"), ("Normal", "[work]"),
    ]:
        (inbox / f"{name}.md").write_text(
            f"---\ntags: {tags}\n---\nMention codex in the body", encoding="utf-8-sig")
    (tmp_path / "Project.md").write_text("---\ntags: codex\n---\n")
    (inbox / "Body.md").write_text("Notes\ntags: codex\n")
    monkeypatch.setenv("OBSIDIAN_IDLE_SAVE_PROTECT_TAGS", "codex, OTHER")
    monkeypatch.setenv("OBSIDIAN_ENV_FILE", str(tmp_path / "none"))
    monkeypatch.setattr(hook.shutil, "which", lambda _: "stub")
    paths = []

    def launch(cmd, **kwargs):
        assert kwargs["cwd"] == tmp_path
        assert "--dangerously-skip-permissions" not in cmd
        assert cmd[cmd.index("--permission-mode") + 1] == "dontAsk"
        assert "--strict-mcp-config" in cmd
        assert cmd[cmd.index("--tools") + 1] == "Read,Write,Edit,Glob,Grep"
        path = Path(cmd[cmd.index("--settings") + 1])
        paths.append(path)
        settings = json.loads(path.read_text(encoding="utf-8"))
        assert settings["disableAllHooks"] is True
        assert "Edit(./**)" in settings["permissions"]["allow"]
        assert sorted(settings["permissions"]["deny"]) == [
            "Edit(./Inbox/First.md)", "Edit(./Inbox/Third.md)", "Edit(./Inbox/imported/Second.md)",
        ]
        assert "link-only" in kwargs["input"] and "catalog" in kwargs["input"]
        assert "First.md" not in kwargs["input"]
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(hook.subprocess, "run", launch)
    prompt = hook.build_prompt(tmp_path, SID, "test", 1, "SAMPLE")
    assert hook.run_claude(prompt, tmp_path, tmp_path / "log", 20) == 0
    assert len(paths) == 1 and not paths[0].exists()


def test_protect_uncertain_headers_and_escape_patterns(tmp_path):
    hook = _load_module()
    inbox = tmp_path / "Inbox"
    assert hook._protected_settings(tmp_path, {"bot"})["permissions"]["deny"] == []
    inbox.mkdir()
    (inbox / "draft (1) [a].md").write_text("---\ntags: bot # origin\n---\n")
    (inbox / "broken.md").write_text("---\ntags: [other]\n")
    (inbox / "invalid.md").write_bytes(b"---\ntags: \xff\n---\n")
    (inbox / "other.md").write_text("---\ntags:\n  - project\nsource: bot\n---\n")
    (inbox / "data.txt").write_text("---\ntags: bot\n---\n")
    deny = hook._protected_settings(tmp_path, {"bot"})["permissions"]["deny"]
    assert deny == [
        "Edit(./Inbox/broken.md)", r"Edit(./Inbox/draft \(1\) \[a\].md)", "Edit(./Inbox/invalid.md)",
    ]


def test_unset_protection_keeps_existing_launch(tmp_path, monkeypatch):
    hook = _load_module()
    monkeypatch.delenv("OBSIDIAN_IDLE_SAVE_PROTECT_TAGS", raising=False)
    monkeypatch.setenv("OBSIDIAN_ENV_FILE", str(tmp_path / "none"))
    monkeypatch.setattr(hook.shutil, "which", lambda _: "stub")
    launch = Mock(return_value=subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(hook.subprocess, "run", launch)
    assert hook.run_claude("unchanged", tmp_path, tmp_path / "log", 20) == 0
    cmd = launch.call_args.args[0]
    assert "--dangerously-skip-permissions" in cmd
    assert json.loads(cmd[cmd.index("--settings") + 1]) == {"disableAllHooks": True}
    assert launch.call_args.kwargs["input"] == "unchanged"


def test_protection_failure_never_retries_without_rules(tmp_path, monkeypatch):
    hook = _load_module()
    monkeypatch.setenv("OBSIDIAN_IDLE_SAVE_PROTECT_TAGS", "codex")
    monkeypatch.setattr(hook.shutil, "which", lambda _: "stub")
    monkeypatch.setattr(hook, "_protected_settings", Mock(side_effect=OSError))
    launch = Mock()
    monkeypatch.setattr(hook.subprocess, "run", launch)
    assert hook.run_claude("prompt", tmp_path, tmp_path / "log", 20) != 0
    launch.assert_not_called()


def test_invalid_protection_setting_keeps_the_turns(tmp_path, monkeypatch):
    hook = _load_module()
    monkeypatch.setenv("OBSIDIAN_IDLE_SAVE_PROTECT_TAGS", "work, *")
    monkeypatch.setenv("OBSIDIAN_ENV_FILE", str(tmp_path / "none"))
    monkeypatch.setenv("OBSIDIAN_IDLE_SAVE_MIN_CHARS", "0")
    monkeypatch.setattr(hook, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(hook, "notify", lambda *args: None)
    monkeypatch.setattr(hook.shutil, "which", lambda _: "stub")
    launch = Mock()
    monkeypatch.setattr(hook.subprocess, "run", launch)
    transcript = tmp_path / "chat.jsonl"
    transcript.write_text(json.dumps(user("Keep these turns")) + "\n")
    hook.fire(Mock(vault=str(tmp_path), transcript=str(transcript), session=SID, delay=0))
    assert (tmp_path / f"{SID}.offset").read_text() == "0"
    launch.assert_not_called()


def test_windows_spawn_has_no_window_and_no_detached_flag(monkeypatch):
    """DETACHED_PROCESS leaves no console, so the claude.exe the save starts opens a visible one."""
    import types
    mod = _load_module()
    seen = {}
    monkeypatch.setattr(mod.subprocess, "Popen", lambda cmd, **kw: seen.update(kw))
    # Only the module's `os` is faked: pathlib must keep seeing the real one.
    monkeypatch.setattr(mod, "os", types.SimpleNamespace(name="nt"))
    mod._spawn_detached(["--fire"])
    flags = seen["creationflags"]
    assert flags & 0x08000000, "CREATE_NO_WINDOW: the fire process gets a hidden console"
    assert flags & 0x200, "CREATE_NEW_PROCESS_GROUP: it outlives the hook"
    assert not flags & 0x8, "DETACHED_PROCESS would give claude.exe a visible console"
    assert "start_new_session" not in seen


def test_notes_summary_reads_well_at_every_count():
    mod = _load_module()
    assert mod.notes_summary([]) == "Nothing new was worth a note."
    assert mod.notes_summary(["a"]) == "Saved to 1 note: a."
    assert mod.notes_summary(["a", "b", "c", "d"]) == "Saved to 4 notes: a, b, c, d."
    assert mod.notes_summary(list("abcdef")) == "Saved to 6 notes: a, b, c, d and 2 more."


def test_note_labels_drop_the_date():
    mod = _load_module()
    assert mod.note_label("2026-12-05") == "daily note"
    assert mod.note_label("2026-12-05 - personal-brand-os") == "personal-brand-os"
    assert mod.note_label("obsidian-second-brain") == "obsidian-second-brain"
    assert mod.note_label("Q4 2026-12-05 plan") == "Q4 2026-12-05 plan", "only a leading date"


def test_a_note_is_listed_once_even_when_two_files_share_its_label(tmp_path):
    mod = _load_module()
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "2026-12-05 - Parser.md").write_text("x", encoding="utf-8")
    (tmp_path / "Parser.md").write_text("x", encoding="utf-8")
    assert mod.changed_notes(tmp_path, time.time() - 60) == ["Parser"]


def test_chat_title_prefers_the_users_own_name(tmp_path):
    mod = _load_module()
    t = tmp_path / "t.jsonl"
    rows = [{"type": "ai-title", "aiTitle": "First guess"},
            {"type": "user", "message": {"content": "hi"}},
            {"type": "ai-title", "aiTitle": "Better   guess"}]
    t.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    assert mod.chat_title(t) == "Better guess", "the newest title wins"
    with t.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "custom-title", "customTitle": "My name"}) + "\n")
    assert mod.chat_title(t) == "My name", "a /rename beats Claude Code's own title"
    quoted = {"type": "user", "message": {"content": '{"type":"custom-title","customTitle":"Fake"}'}}
    with t.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(quoted) + "\n")
    assert mod.chat_title(t) == "My name", "a title quoted inside a message is not the title"
    lookalike = {"type": "user", "customTitle": "Fake", "message": {"content": "custom-title"}}
    with t.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(lookalike) + "\n")
    assert mod.chat_title(t) == "My name", "only a custom-title entry names the chat"
    with t.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "custom-title", "customTitle": "  "}) + "\n")
    assert mod.chat_title(t) == "My name", "a blank title is passed over, not shown"
    assert mod.chat_title(tmp_path / "missing.jsonl") == ""


# ── pure helpers (every platform) ────────────────────────────────────────────

def test_a_rewritten_transcript_starts_over(tmp_path):
    mod = _load_module()
    t = tmp_path / "t.jsonl"
    t.write_bytes(b'{"a": 1}\n{"b": 2}\n')
    lines, end, start = mod.new_lines(t, 10_000)
    assert start == 0 and len(lines) == 2 and end == t.stat().st_size


def test_cut_middle_keeps_short_text_whole():
    mod = _load_module()
    assert mod.cut_middle("short", 100) == ("short", 0)


def test_bad_integer_knob_falls_back_to_default(monkeypatch):
    mod = _load_module()
    monkeypatch.setenv("OBSIDIAN_IDLE_SAVE_SECONDS", "5m")
    assert mod._int("OBSIDIAN_IDLE_SAVE_SECONDS", 300) == 300


def test_hook_scripts_parse_and_are_executable():
    r = subprocess.run([BASH, "-n", str(HOOK_SH)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    if os.name != "nt":
        assert os.access(HOOK_SH, os.X_OK)
