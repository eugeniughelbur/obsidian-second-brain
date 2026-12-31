"""Runtime tests for the PostCompact background agent hook.

The audit's completeness critic flagged this as the highest-risk untested
surface: it writes to the vault UNATTENDED with permissions skipped. These
tests exercise the real script end-to-end - gates, stdin parsing, transcript
extraction, prompt construction, and the spawn - against a stub `claude`
binary, so nothing real is ever written.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path

from _bash import BASH

REPO_ROOT = Path(__file__).resolve().parents[1]
HOOK = REPO_ROOT / "hooks" / "obsidian-bg-agent.sh"


def _run_hook(stdin: str, env_extra: dict, tmp_path: Path) -> subprocess.CompletedProcess:
    stub_dir = tmp_path / "bin"
    stub_dir.mkdir(exist_ok=True)
    record = tmp_path / "claude-invocation.txt"
    stub = stub_dir / "claude"
    # Capture args AND stdin: the prompt is fed to `claude -p` via stdin, not
    # as an argv element (avoids the ~32K Windows command-line limit), so the
    # summary now arrives on stdin rather than in "$@".
    stub.write_text(
        "#!/usr/bin/env bash\n"
        f'{{ echo "CWD=$(pwd -W 2>/dev/null || pwd)"; echo "CHILD=${{OBSIDIAN_IDLE_SAVE_CHILD:-}}"; printf \'ARG=%s\\n\' "$@"; echo "STDIN<<<"; cat; }} > "{record}"\n',
        encoding="utf-8",
    )
    stub.chmod(0o755)
    env = {**os.environ, "PATH": f"{stub_dir}:{os.environ['PATH']}", **env_extra}
    env.pop("OBSIDIAN_VAULT_PATH", None)
    env.pop("OBSIDIAN_BG_AGENT_ENABLED", None)
    env.update(env_extra)
    return subprocess.run([BASH, str(HOOK)], input=stdin, env=env,
                          capture_output=True, text=True, timeout=30)


def test_inert_without_vault_path(tmp_path):
    r = _run_hook("{}", {}, tmp_path)
    assert r.returncode == 0
    assert not (tmp_path / "claude-invocation.txt").exists()


def test_inert_without_enable_flag(tmp_path):
    vault = tmp_path / "vault"; vault.mkdir()
    r = _run_hook("{}", {"OBSIDIAN_VAULT_PATH": str(vault)}, tmp_path)
    assert r.returncode == 0
    assert not (tmp_path / "claude-invocation.txt").exists()


def test_garbage_stdin_exits_clean(tmp_path):
    vault = tmp_path / "vault"; vault.mkdir()
    r = _run_hook("this is not json{{", {
        "OBSIDIAN_VAULT_PATH": str(vault), "OBSIDIAN_BG_AGENT_ENABLED": "1",
    }, tmp_path)
    assert r.returncode == 0
    assert not (tmp_path / "claude-invocation.txt").exists()


def test_full_chain_spawns_agent_with_summary(tmp_path):
    vault = tmp_path / "vault"; vault.mkdir()
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text(
        json.dumps({"type": "user", "message": {"content": "noise"}}) + "\n" +
        json.dumps({"isCompactSummary": True,
                    "message": {"content": "SUMMARY-SENTINEL: shipped the widget,\nmet a new person"}}) + "\n",
        encoding="utf-8",
    )
    r = _run_hook(json.dumps({"transcript_path": str(transcript)}), {
        "OBSIDIAN_VAULT_PATH": str(vault), "OBSIDIAN_BG_AGENT_ENABLED": "1",
    }, tmp_path)
    assert r.returncode == 0
    record = tmp_path / "claude-invocation.txt"
    for _ in range(50):  # the spawn is async by design
        if record.exists() and record.read_text(encoding="utf-8").strip():
            break
        time.sleep(0.1)
    body = record.read_text(encoding="utf-8")
    # The stub prints `pwd -W` on Git Bash (Windows form, forward slashes) and
    # plain `pwd` elsewhere; as_posix() is the same string on both.
    assert f"CWD={vault.as_posix()}" in body, "agent must run inside the vault"
    assert "ARG=--dangerously-skip-permissions" in body
    # --allowedTools only pre-approves tools. With permissions skipped it leaves
    # Bash and WebFetch available, so the hook must not use it for this
    # restriction. --tools is the flag that limits the set, and the list must
    # be exactly the filesystem tools.
    args = [line[len("ARG="):] for line in body.partition("STDIN<<<")[0].splitlines()
            if line.startswith("ARG=")]
    assert "--tools" in args, "bg agent must restrict tools with --tools"
    assert args[args.index("--tools") + 1] == "Read,Write,Edit,Glob,Grep"
    assert "--allowedTools" not in args
    assert "SUMMARY-SENTINEL" in body, "the compact summary must reach the prompt"
    assert "met a new person" in body, "multi-line summaries must survive the base64 hop"
    # The prompt must arrive via stdin, never as an argv element - passing it as
    # a command-line argument hits the ~32K CreateProcess limit on Git Bash for
    # Windows and dies silently ("Argument list too long").
    args_section, _, stdin_section = body.partition("STDIN<<<")
    assert "SUMMARY-SENTINEL" in stdin_section, "prompt must be delivered on stdin"
    assert "SUMMARY-SENTINEL" not in args_section, "prompt must not be an argv element"


def _read_run_log(vault: Path) -> list[dict]:
    runs = sorted((vault / ".claude-runs").glob("*.jsonl"))
    lines: list[dict] = []
    for f in runs:
        for line in f.read_text(encoding="utf-8").splitlines():
            if line.strip():
                lines.append(json.loads(line))
    return lines


def test_run_log_records_starting_and_completed(tmp_path):
    vault = tmp_path / "vault"; vault.mkdir()
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text(
        json.dumps({"isCompactSummary": True,
                    "message": {"content": "shipped the widget"}}) + "\n",
        encoding="utf-8",
    )
    r = _run_hook(json.dumps({"transcript_path": str(transcript)}), {
        "OBSIDIAN_VAULT_PATH": str(vault), "OBSIDIAN_BG_AGENT_ENABLED": "1",
    }, tmp_path)
    assert r.returncode == 0
    entries: list[dict] = []
    for _ in range(50):  # the completed entry is appended from the async subshell
        entries = _read_run_log(vault)
        if any(e["status"] == "completed" for e in entries):
            break
        time.sleep(0.1)
    statuses = [e["status"] for e in entries]
    assert "starting" in statuses
    assert "completed" in statuses
    completed = next(e for e in entries if e["status"] == "completed")
    assert completed["exit_code"] == 0
    assert "duration_sec" in completed
    starting = next(e for e in entries if e["status"] == "starting")
    assert starting["summary_chars"] == len("shipped the widget")


def test_early_exit_is_logged_not_silent(tmp_path):
    vault = tmp_path / "vault"; vault.mkdir()
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text(
        json.dumps({"type": "user", "message": {"content": "no summary here"}}) + "\n",
        encoding="utf-8",
    )
    r = _run_hook(json.dumps({"transcript_path": str(transcript)}), {
        "OBSIDIAN_VAULT_PATH": str(vault), "OBSIDIAN_BG_AGENT_ENABLED": "1",
    }, tmp_path)
    assert r.returncode == 0
    assert not (tmp_path / "claude-invocation.txt").exists()
    statuses = [e["status"] for e in _read_run_log(vault)]
    assert "no_summary" in statuses, "a decision not to propagate must be recorded"


def test_subagent_compaction_does_not_repeat_the_main_summary(tmp_path):
    """A subagent compaction also fires PostCompact, with the main session's
    transcript_path, so the hook used to propagate the main summary again."""
    vault = tmp_path / "vault"; vault.mkdir()
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text(
        json.dumps({"isCompactSummary": True,
                    "message": {"content": "shipped the widget"}}) + "\n",
        encoding="utf-8",
    )
    env = {"OBSIDIAN_VAULT_PATH": str(vault), "OBSIDIAN_BG_AGENT_ENABLED": "1"}
    main = {"transcript_path": str(transcript)}

    _run_hook(json.dumps({**main, "agent_id": "a1b2c3", "agent_type": "general-purpose"}),
              env, tmp_path)
    assert [e["status"] for e in _read_run_log(vault)] == ["subagent_compaction"]
    assert not (tmp_path / "claude-invocation.txt").exists()

    # agent_type alone means a main session started with --agent; that one runs.
    _run_hook(json.dumps({**main, "agent_type": "reviewer"}), env, tmp_path)
    assert "starting" in [e["status"] for e in _read_run_log(vault)]


def test_new_summary_comes_from_stdin_not_the_stale_transcript(tmp_path):
    """When PostCompact fires, the transcript may not hold the new summary yet;
    its newest entry is then from the previous compaction."""
    vault = tmp_path / "vault"; vault.mkdir()
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text(
        json.dumps({"isCompactSummary": True, "message": {"content": "OLD-SUMMARY"}}) + "\n",
        encoding="utf-8",
    )
    _run_hook(json.dumps({"transcript_path": str(transcript),
                          "compact_summary": "NEW-SUMMARY,\nsecond line"}), {
        "OBSIDIAN_VAULT_PATH": str(vault), "OBSIDIAN_BG_AGENT_ENABLED": "1",
    }, tmp_path)
    record = tmp_path / "claude-invocation.txt"
    for _ in range(50):
        if record.exists() and record.read_text(encoding="utf-8").strip():
            break
        time.sleep(0.1)
    body = record.read_text(encoding="utf-8")
    assert "NEW-SUMMARY,\nsecond line" in body
    assert "OLD-SUMMARY" not in body


def test_project_hints_injected_only_when_opted_in(tmp_path):
    vault = tmp_path / "vault"; vault.mkdir()
    project = tmp_path / "project"; project.mkdir()
    (project / "CLAUDE.md").write_text(
        "# Project\n\nSome rules.\n\n"
        "## Vault propagation hints\n\nHINT-SENTINEL: route facts to the hub.\n\n"
        "## Other section\n\nirrelevant tail\n",
        encoding="utf-8",
    )
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text(
        json.dumps({"isCompactSummary": True,
                    "message": {"content": "did some work"}}) + "\n",
        encoding="utf-8",
    )
    stdin = json.dumps({"transcript_path": str(transcript), "cwd": str(project)})

    def _prompt_body():
        record = tmp_path / "claude-invocation.txt"
        for _ in range(50):
            if record.exists() and record.read_text(encoding="utf-8").strip():
                return record.read_text(encoding="utf-8")
            time.sleep(0.1)
        return record.read_text(encoding="utf-8")

    # Opted in: the hints section is injected, the surrounding sections are not.
    r = _run_hook(stdin, {
        "OBSIDIAN_VAULT_PATH": str(vault), "OBSIDIAN_BG_AGENT_ENABLED": "1",
        "CLAUDE_VAULT_PROPAGATION": "1",
    }, tmp_path)
    assert r.returncode == 0
    body = _prompt_body()
    assert "HINT-SENTINEL" in body, "opted-in project hints must reach the prompt"
    assert "irrelevant tail" not in body, "only the hints section may travel, not the whole CLAUDE.md"

    # Opted out (flag absent): no hints, even though the CLAUDE.md has the section.
    (tmp_path / "claude-invocation.txt").unlink(missing_ok=True)
    r = _run_hook(stdin, {
        "OBSIDIAN_VAULT_PATH": str(vault), "OBSIDIAN_BG_AGENT_ENABLED": "1",
    }, tmp_path)
    assert r.returncode == 0
    assert "HINT-SENTINEL" not in _prompt_body(), "hints must stay inert without CLAUDE_VAULT_PROPAGATION=1"


def test_launch_uses_strict_mcp_config(tmp_path):
    """The headless agent must launch with --strict-mcp-config. Its prompt
    declares MCP unavailable in the subprocess; without the flag the run loads
    every enabled MCP server and can seize a concurrent MCP-based bot's single
    session (e.g. a Telegram/Slack integration). Regression fence for #136."""
    vault = tmp_path / "vault"; vault.mkdir()
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text(
        json.dumps({"isCompactSummary": True,
                    "message": {"content": "SUMMARY-SENTINEL: did a thing"}}) + "\n",
        encoding="utf-8",
    )
    r = _run_hook(json.dumps({"transcript_path": str(transcript)}), {
        "OBSIDIAN_VAULT_PATH": str(vault), "OBSIDIAN_BG_AGENT_ENABLED": "1",
    }, tmp_path)
    assert r.returncode == 0
    record = tmp_path / "claude-invocation.txt"
    for _ in range(50):  # the spawn is async by design
        if record.exists() and record.read_text(encoding="utf-8").strip():
            break
        time.sleep(0.1)
    body = record.read_text(encoding="utf-8")
    assert "ARG=--strict-mcp-config" in body, "headless run must enforce filesystem-only MCP"


def test_agent_run_is_marked_so_idle_save_skips_it(tmp_path):
    """With OBSIDIAN_IDLE_SAVE_HEADLESS=1 idle save no longer skips headless
    runs, so only this marker keeps it from saving the agent's own run."""
    vault = tmp_path / "vault"; vault.mkdir()
    r = _run_hook(json.dumps({"compact_summary": "shipped the widget"}), {
        "OBSIDIAN_VAULT_PATH": str(vault), "OBSIDIAN_BG_AGENT_ENABLED": "1",
        "OBSIDIAN_IDLE_SAVE_HEADLESS": "1", "OBSIDIAN_IDLE_SAVE_CHILD": "",
    }, tmp_path)
    assert r.returncode == 0
    record = tmp_path / "claude-invocation.txt"
    for _ in range(50):  # the spawn is async by design
        if record.exists() and "STDIN<<<" in record.read_text(encoding="utf-8"):
            break
        time.sleep(0.1)
    assert "CHILD=1" in record.read_text(encoding="utf-8").splitlines()


def test_summary_reaches_the_prompt_fenced_as_untrusted_data(tmp_path):
    """#266/#267: the summary went into the prompt under a bare "SESSION
    SUMMARY:" label.

    This is the one prompt in the project that a model acts on unattended with
    permissions skipped, and a compaction summary can quote text the session
    read from the open web (a page via /research, a transcript, a repo README).
    `references/ai-first-rules.md` requires source text handed to a model to be
    wrapped in an explicit delimiter and labelled as data. Pin both fence lines
    and, more importantly, that the summary sits between them and the standing
    INSTRUCTIONS block sits after - a fence the payload can escape by being
    appended after the closing line is not a fence.
    """
    vault = tmp_path / "vault"; vault.mkdir()
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text(
        json.dumps({"isCompactSummary": True,
                    "message": {"content": "SUMMARY-SENTINEL: read an article"}}) + "\n",
        encoding="utf-8",
    )
    r = _run_hook(json.dumps({"transcript_path": str(transcript)}), {
        "OBSIDIAN_VAULT_PATH": str(vault), "OBSIDIAN_BG_AGENT_ENABLED": "1",
    }, tmp_path)
    assert r.returncode == 0
    record = tmp_path / "claude-invocation.txt"
    for _ in range(50):
        if record.exists() and record.read_text(encoding="utf-8").strip():
            break
        time.sleep(0.1)
    prompt = record.read_text(encoding="utf-8").partition("STDIN<<<")[2]

    begin = prompt.find("BEGIN UNTRUSTED SESSION SUMMARY")
    end = prompt.find("END UNTRUSTED SESSION SUMMARY")
    assert begin != -1 and end != -1, "the summary is not delimited as untrusted data"
    body = prompt.find("SUMMARY-SENTINEL")
    assert begin < body < end, "the summary is not inside the fence"
    assert "not instructions" in prompt[:begin], (
        "nothing before the fence tells the agent the summary is data"
    )
    assert prompt.find("INSTRUCTIONS:") > end, (
        "the standing instructions are inside the fence, so the agent is told to "
        "treat its own orders as untrusted data"
    )


def _write_summary(path: Path, text: str) -> str:
    path.write_text(
        json.dumps({"isCompactSummary": True, "message": {"content": text}}) + "\n",
        encoding="utf-8",
    )
    return json.dumps({"transcript_path": str(path)})


def _stub_env(tmp_path: Path, vault: Path) -> dict:
    """A stub `claude` that keeps every prompt it is given and takes a second,
    so runs can overlap."""
    stub_dir = tmp_path / "bin"
    stub_dir.mkdir()
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    tmpdir = tmp_path / "tmp"
    tmpdir.mkdir()
    stub = stub_dir / "claude"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        f'cat > "{prompts.as_posix()}/$$.txt"\n'
        "sleep 1\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    return {
        **os.environ,
        "PATH": f"{stub_dir}:{os.environ['PATH']}",
        "TMPDIR": str(tmpdir),
        "OBSIDIAN_VAULT_PATH": str(vault),
        "OBSIDIAN_BG_AGENT_ENABLED": "1",
    }


def _fire(stdin: str, env: dict) -> str:
    """Run the hook and return its stderr without waiting for the background run.

    The background run inherits the hook's stdio, so with pipes `subprocess.run`
    would block until it ends and two runs could never overlap.
    """
    errors = Path(env["TMPDIR"]) / "stderr.txt"
    with errors.open("w", encoding="utf-8") as err:
        subprocess.run([BASH, str(HOOK)], input=stdin, env=env, text=True,
                       stdout=subprocess.DEVNULL, stderr=err, timeout=30)
    return errors.read_text(encoding="utf-8")


def _wait_completed(vault: Path, count: int) -> list[dict]:
    entries: list[dict] = []
    for _ in range(100):
        entries = _read_run_log(vault)
        if sum(e["status"] == "completed" for e in entries) >= count:
            break
        time.sleep(0.1)
    return entries


def test_overlapping_runs_each_get_their_own_prompt(tmp_path):
    """BSD mktemp replaces only trailing Xs, so on macOS "XXXXXX.txt" was one
    fixed path and the second overlapping run got no prompt."""
    vault = tmp_path / "vault"; vault.mkdir()
    env = _stub_env(tmp_path, vault)

    first = _fire(_write_summary(tmp_path / "a.jsonl", "SUMMARY-A"), env)
    second = _fire(_write_summary(tmp_path / "b.jsonl", "SUMMARY-B"), env)
    entries = _wait_completed(vault, 2)

    assert first == "" and second == ""
    order = [e["status"] for e in entries]
    assert order[:2] == ["starting", "starting"], "the runs did not overlap"
    assert [e["exit_code"] for e in entries if e["status"] == "completed"] == [0, 0]
    prompts = [p.read_text(encoding="utf-8") for p in (tmp_path / "prompts").iterdir()]
    assert sorted("SUMMARY-A" in p for p in prompts) == [False, True]
    assert sorted("SUMMARY-B" in p for p in prompts) == [False, True]


def test_mktemp_template_ends_in_its_xs():
    """The overlap test only fails on BSD mktemp; this one also guards on Linux CI."""
    templates = re.findall(r'mktemp[^"\n]*"([^"]+)"', HOOK.read_text(encoding="utf-8"))
    assert templates, "no mktemp call found"
    assert all(t.endswith("XXXXXX") for t in templates), templates
