"""Session archive fence: raw chats kept, tool output and secrets not.

All transcripts are synthetic. Fake secrets are built by concatenation so no
secret scanner mistakes this file for a leak.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import session_archive as sa  # noqa: E402

FAKE_ANTHROPIC = "sk-" + "ant-" + "A1b2C3d4" * 4
FAKE_GITHUB = "ghp" + "_" + "Z9y8X7w6" * 5


def entry(kind, content, n, **extra):
    return {"type": kind, "uuid": f"u{n}", "sessionId": "abcd1234-0000-0000-0000-000000000000",
            "cwd": "/work/demo", "timestamp": f"2026-10-28T10:{n:02d}:00Z",
            "message": {"role": kind, "content": content}, **extra}


def write_transcript(path: Path, entries) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")
    return path


def sample(tmp_path: Path) -> Path:
    return write_transcript(tmp_path / "t.jsonl", [
        {"type": "ai-title", "aiTitle": "Demo chat"},
        entry("user", "<system-reminder>injected rules</system-reminder>My commute is 45 minutes", 1),
        entry("assistant", [{"type": "thinking", "thinking": "private reasoning"},
                            {"type": "text", "text": "Noted."},
                            {"type": "tool_use", "name": "Bash", "input": {"command": "env"}}], 2),
        entry("user", [{"type": "tool_result", "content": "OPENAI_API_KEY=leaked"}], 3),
        entry("assistant", [{"type": "text", "text": "Saved it."}], 4),
        entry("user", "subagent chatter", 5, isSidechain=True),
        entry("user", "skill body", 6, isMeta=True),
        entry("user", f"my key is {FAKE_ANTHROPIC} and token {FAKE_GITHUB}", 7),
    ])


def test_answers_to_agent_questions_are_kept(tmp_path):
    path = write_transcript(tmp_path / "q.jsonl", [
        entry("user", "pick a title", 1),
        entry("assistant", [{"type": "tool_use", "name": "AskUserQuestion", "input": {}}], 2),
        entry("user", [{"type": "tool_result", "content": "The user answered: ..."}], 3,
              toolUseResult={"questions": [], "answers": {"Which title?": "neither, too vague"}}),
    ])
    text = "\n".join(t["text"] for t in sa.read_claude_code(path)["turns"])
    assert "Which title?" in text and "neither, too vague" in text
    assert "The user answered" not in text


@pytest.mark.parametrize("name", ["mcp__t3-code__send_to_user", "mcp__t3_code__send_to_user"])
def test_confirmed_t3_messages_are_agent_speech(tmp_path, name):
    calls = [{"type": "tool_use", "id": key, "name": name,
              "input": {"message": text, "other": "PRIVATE"}}
             for key, text in [("a", "First"), ("b", "Second")]]
    result = {"type": "tool_result", "tool_use_id": "b", "content": "PRIVATE"}
    path = write_transcript(tmp_path / "t.jsonl", [
        entry("assistant", [{"type": "text", "text": "Working"}, *calls], 1),
        entry("user", [result, {"type": "text", "text": "Go ahead"}], 2),
        entry("user", [result, dict(result, tool_use_id="a")], 3),
    ])
    turns = sa.read_claude_code(path)["turns"]
    assert [(t["role"], t["text"]) for t in turns] == [
        ("agent", "Working"), ("agent", "Second"), ("user", "Go ahead"), ("agent", "First")]
    assert turns[1]["time"].endswith("10:02:00Z")


def test_only_a_successful_matching_t3_result_can_release_a_message(tmp_path):
    send = {"type": "tool_use", "name": "mcp__t3-code__send_to_user", "input": {"message": "PRIVATE"}}
    result = {"type": "tool_result", "content": "PRIVATE"}
    path = write_transcript(tmp_path / "t.jsonl", [
        entry("assistant", [dict(send, id="failed"), dict(send, id="missing"),
                            dict(send, id="other", name="mcp__other__send_to_user"),
                            dict(send, id="bad", input={"message": 42}), send], 1),
        entry("user", [dict(result, tool_use_id="failed", is_error=True),
                       dict(result, tool_use_id="other"), dict(result, tool_use_id="bad"),
                       dict(result, tool_use_id="unknown"), result], 2),
        entry("user", [dict(result, tool_use_id="failed")], 3),
        entry("user", [dict(result, tool_use_id="missing")], 4, isSidechain=True),
        entry("assistant", [dict(send, id="interrupted")], 5),
        entry("user", [dict(result, tool_use_id="interrupted")], 6, toolUseResult={"interrupted": True}),
        entry("assistant", [dict(send, id="error")], 7),
        entry("user", [dict(result, tool_use_id="error")], 8, toolUseResult={"isError": True}),
    ])
    assert sa.read_claude_code(path)["turns"] == []


def test_t3_message_is_redacted_in_the_archive(tmp_path):
    send = {"type": "tool_use", "name": "mcp__t3-code__send_to_user", "id": "one",
            "input": {"message": "Visible " + FAKE_GITHUB}}
    path = write_transcript(tmp_path / "t.jsonl", [
        entry("user", "Status?", 1),
        entry("assistant", [send], 2),
        entry("user", [{"type": "tool_result", "tool_use_id": "one", "content": "PRIVATE"}], 3),
    ])
    result = sa.archive(path, tmp_path / "vault")
    note = (tmp_path / "vault" / result["paths"][0]).read_text(encoding="utf-8")
    assert "Visible [REDACTED:github-token]" in note
    assert FAKE_GITHUB not in note and "PRIVATE" not in note


def test_reader_keeps_only_what_was_said(tmp_path):
    session = sa.read_claude_code(sample(tmp_path))
    text = "\n".join(t["text"] for t in session["turns"])
    assert "My commute is 45 minutes" in text
    assert "Noted." in text and "Saved it." in text
    for dropped in ("injected rules", "private reasoning", "leaked", "subagent chatter",
                    "skill body", '"command"'):
        assert dropped not in text
    # The tool result between the two agent blocks is dropped. They are two minutes
    # apart, so each keeps its own turn and time (#470).
    assert [t["role"] for t in session["turns"]] == ["user", "agent", "agent", "user"]
    assert session["title"] == "Demo chat"


def test_secrets_are_redacted_before_writing(tmp_path, monkeypatch):
    monkeypatch.setenv(sa.ENABLE_KEY, "1")
    result = sa.archive(sample(tmp_path), tmp_path / "vault")
    note = (tmp_path / "vault" / result["paths"][0]).read_text(encoding="utf-8")
    assert FAKE_ANTHROPIC not in note and FAKE_GITHUB not in note
    assert "[REDACTED:api-key]" in note and "[REDACTED:github-token]" in note
    assert result["redactions"] == 2
    assert "redactions: 2" in note


def test_redact_env_and_bearer_shapes():
    text, n = sa.redact("export MY_SERVICE_TOKEN=abcdef123456 and Authorization: Bearer "
                        + "q" * 24)
    assert "abcdef123456" not in text and "q" * 24 not in text
    assert n == 2
    text, n = sa.redact('{"api_key": "' + "k" * 20 + '"}')
    assert "k" * 20 not in text and n == 1
    # Facts that merely look secret-adjacent must survive.
    for keep in ("the commit is 0e339f7 and max_tokens: 1000",
                 '"Action": "secretsmanager:GetSecretValue"',
                 "set OPENROUTER_API_KEY in your env"):
        clean, n = sa.redact(keep)
        assert n == 0 and clean == keep


def test_note_is_a_raw_source_capture(tmp_path):
    result = sa.archive(sample(tmp_path), tmp_path / "vault")
    assert result["paths"] == ["raw/sessions/2026-10-28 - Demo chat (abcd1234) part 1.md"]
    note = (tmp_path / "vault" / result["paths"][0]).read_text(encoding="utf-8")
    for line in ("type: source", "source_type: session", "capture_scope: bounded-local",
                 "ai-first: true", 'session_id: "abcd1234-0000-0000-0000-000000000000"'):
        assert line in note


def test_second_save_refreshes_the_same_file(tmp_path):
    path = sample(tmp_path)
    vault = tmp_path / "vault"
    first = sa.archive(path, vault)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "ai-title", "aiTitle": "Renamed later"}) + "\n")
        fh.write(json.dumps(entry("user", "one more thing", 8)) + "\n")
    second = sa.archive(path, vault)
    assert second["paths"] == first["paths"]
    files = list((vault / "raw" / "sessions").iterdir())
    assert len(files) == 1
    assert "one more thing" in files[0].read_text(encoding="utf-8")


def test_long_chat_splits_into_linked_parts_that_embed_whole(tmp_path):
    turns = []
    for n in range(1, 41):
        kind = "user" if n % 2 else "assistant"
        content = f"fact number {n} " + "x" * 900
        turns.append(entry(kind, content if kind == "user" else [{"type": "text", "text": content}], n))
    turns.append(entry("user", "y" * 20000, 50))  # one turn longer than a part
    vault = tmp_path / "vault"
    result = sa.archive(write_transcript(tmp_path / "long.jsonl", turns), vault)
    notes = [(vault / p).read_text(encoding="utf-8") for p in result["paths"]]
    assert len(notes) > 3
    joined = "\n".join(notes)
    for n in range(1, 41):
        assert f"fact number {n} " in joined
    assert joined.count("y" * 100) >= 20000 // 100 - len(notes)
    for i, note in enumerate(notes, 1):
        body = note.split("\n---\n", 1)[1]
        assert len(body) < 9000, "part would overflow the 8-chunk embed cap"
        assert f"part: {i}" in note and f"parts: {len(notes)}" in note
    assert "next: [[" in notes[0] and "previous: [[" in notes[-1]


def test_unsplit_file_from_earlier_version_is_replaced(tmp_path):
    vault = tmp_path / "vault"
    sessions = vault / "raw" / "sessions"
    sessions.mkdir(parents=True)
    old = sessions / "2026-10-28 - Old title (abcd1234).md"
    old.write_text('---\nsession_id: "abcd1234-0000-0000-0000-000000000000"\n---\n',
                   encoding="utf-8")
    other = sessions / "2026-10-28 - Someone else (abcd1234).md"
    other.write_text('---\nsession_id: "abcd1234-ffff"\n---\n', encoding="utf-8")
    result = sa.archive(sample(tmp_path), vault)
    assert result["paths"] == ["raw/sessions/2026-10-28 - Old title (abcd1234) part 1.md"]
    assert not old.exists() and other.exists()


def test_latest_picks_the_newest_session_for_the_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cc"))
    folder = tmp_path / "cc" / "projects" / "-work-demo-app"
    old = write_transcript(folder / "old.jsonl", [entry("user", "old", 1)])
    new = write_transcript(folder / "new.jsonl", [entry("user", "new", 2)])
    os.utime(old, (1_000_000, 1_000_000))
    assert sa.latest_transcript("/work/demo.app") == new
    assert sa.latest_transcript("/nowhere") is None


def test_flag_off_writes_nothing(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    env = {k: v for k, v in os.environ.items() if k != sa.ENABLE_KEY}
    env["OBSIDIAN_ENV_FILE"] = str(tmp_path / "no-config.env")
    out = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "session_archive.py"),
         "--transcript", str(sample(tmp_path)), "--vault", str(vault), "--json"],
        capture_output=True, text=True, env=env, check=True)
    assert json.loads(out.stdout)["status"] == "off"
    assert not (vault / "raw").exists()


# ── #470 and #475: who said it, and when ────────────────────────────────────

def queued(prompt, n, **att):
    return {"type": "attachment", "uuid": f"q{n}", "timestamp": f"2026-10-28T10:{n:02d}:00Z",
            "attachment": {"type": "queued_command", "commandMode": "prompt",
                           "prompt": prompt, **att}}


def test_a_message_typed_mid_turn_is_kept_as_the_users(tmp_path):
    path = write_transcript(tmp_path / "q.jsonl", [
        entry("user", "rename the parser", 1),
        queued("also drop the second limit", 2),
        queued([{"type": "text", "text": "and keep the old name as an alias"}], 3),
        entry("assistant", [{"type": "text", "text": "Done."}], 4),
    ])
    turns = sa.read_claude_code(path)["turns"]
    assert [t["role"] for t in turns] == ["user", "user", "user", "agent"]
    assert turns[1]["text"] == sa.QUEUED_NOTE + "also drop the second limit"
    assert turns[2]["text"] == sa.QUEUED_NOTE + "and keep the old name as an alias"


@pytest.mark.parametrize("extra", [
    {"origin": {"kind": "task-notification"}, "commandMode": "task-notification"},
    {"origin": {"kind": "peer"}},
    {"commandMode": "bash"},
    {"prompt": "<task-notification><task-id>x</task-id></task-notification>"},
    {"prompt": "<agent-message from='peer'>status</agent-message>"},
])
def test_queued_messages_not_typed_by_the_user_stay_out(tmp_path, extra):
    extra = {"prompt": "NOT-THE-USER", **extra}
    path = write_transcript(tmp_path / "q.jsonl", [
        entry("user", "hello", 1), queued(extra.pop("prompt"), 2, **extra)])
    text = "\n".join(t["text"] for t in sa.read_claude_code(path)["turns"])
    assert "NOT-THE-USER" not in text and "task-id" not in text and "status" not in text


def test_a_speakers_messages_merge_only_within_one_minute(tmp_path):
    early = entry("user", "first, same minute", 6)
    same = entry("user", "second, same minute", 6, uuid="u6b")
    later = entry("user", "four minutes later", 10)
    path = write_transcript(tmp_path / "m.jsonl", [early, same, later])
    turns = sa.read_claude_code(path)["turns"]
    assert [t["text"] for t in turns] == ["first, same minute\n\nsecond, same minute",
                                         "four minutes later"]
    assert turns[1]["time"] == "2026-10-28T10:10:00Z"


@pytest.mark.parametrize("marker", ["[Request interrupted by user]",
                                    "[Request interrupted by user for tool use]"])
def test_an_interruption_marker_is_not_the_users_words(tmp_path, marker):
    path = write_transcript(tmp_path / "i.jsonl", [
        entry("user", "run the tests", 1),
        entry("user", marker, 1, uuid="u1b", rowSource="harness", interruptedByCancel=True),
    ])
    turns = sa.read_claude_code(path)["turns"]
    assert [t["text"] for t in turns] == ["run the tests"]


def test_a_relayed_agent_message_is_not_labelled_user(tmp_path):
    brief = ('[T3 Code: the agent in T3 thread "abc" sent this message, not the user.]\n'
             "Review the parser branch.")
    path = write_transcript(tmp_path / "r.jsonl", [
        entry("user", brief, 1), entry("user", "the human reply", 3)])
    turns = sa.read_claude_code(path)["turns"]
    assert [t["role"] for t in turns] == ["relay", "user"]
    blocks, _ = sa._blocks(turns)
    assert blocks[0].startswith("**Other agent**") and blocks[1].startswith("**User**")


PR_UPDATE = ("Update on pull request #12 (https://github.com/example/demo/pull/12), "
             "which T3 Code is watching for you:\n- Checks passed.")
ORCA = ("---- From: ORCA:ITEMS (orca:items) (status) ----\n"
        'Subject: Orca checked back (item 12 "Example")\nPlease review.')

SCHEDULED = ('[T3 Code: scheduled task "scheduled-task:1" sent this prompt, not the user typing '
             "in this chat.]\n\nCheck the queue.")
DELEGATED = ("Delegated task node:delegated-task:a (Two images) in child thread "
             "thread:delegated-task:a [completed]:\n- Done.")


@pytest.mark.parametrize("notice", [
    PR_UPDATE,
    "Update on pull request #12, which T3 Code is watching for you:\n- New comment.",
    'Follow-up check 1 of 2 ("Example"), started by the T3 workflow follow-up. Check again.',
    "Recurring scheduled review, started by Windows Task Scheduler (set up 2026-01-01).",
    ORCA,
    ORCA.replace("----", "\u2500" * 4).replace("\n", "\r\n"),
    SCHEDULED,
    DELEGATED,
    'Delegated task "Check the guide" [completed] in child thread thread:delegated-task:b:\nDone.',
])
def test_notices_stay_separate_from_the_person_in_the_same_minute(tmp_path, notice):
    path = write_transcript(tmp_path / "t.jsonl", [
        entry("user", "Before", 1),
        entry("user", notice, 1, uuid="notice"),
        entry("user", "After", 1, uuid="reply"),
    ])
    turns = sa.read_claude_code(path)["turns"]
    assert [(t["role"], t["text"]) for t in turns] == [
        ("user", "Before"), ("automation", notice), ("user", "After")]
    blocks, _ = sa._blocks(turns)
    assert blocks[1].startswith("**Automation**")


def test_queued_notices_keep_their_source_and_drop_the_rules_preamble(tmp_path):
    wrapped = "[Orca rules update: " + "PRIVATE " * 3000 + "]\r\n" + ORCA
    path = write_transcript(tmp_path / "q.jsonl", [
        queued(wrapped, 1), queued(PR_UPDATE, 2), queued("Use option B", 3),
    ])
    turns = sa.read_claude_code(path)["turns"]
    assert [(t["role"], t["text"]) for t in turns] == [
        ("automation", ORCA), ("automation", PR_UPDATE), ("user", sa.QUEUED_NOTE + "Use option B")]


@pytest.mark.parametrize("text", [
    "Explain this reminder:\n" + ORCA, "Orca checked back on my item",
    "Subject: Orca checked back (item 12)", "[Orca: current context]\nUse option B",
    "Update on pull request #12 please", "Can you explain this?\n" + PR_UPDATE,
    "Update on pull request #12, which T3 Code is watching for you: what does this mean?",
    "Recurring scheduled review, started by Windows Task Scheduler yesterday. Did it run?",
    "Follow-up check 1 of 2 is done", "Recurring scheduled review, please reschedule it",
    "Delegated task is done, what next?", "Why does it say this?\n" + DELEGATED,
    "T3 Code: scheduled task did not run", "What is this?\n" + SCHEDULED,
    "Continue where you left off.", "Continue where you left off. Your last turn was cut short.",
])
def test_similar_human_words_stay_user_text(tmp_path, text):
    path = write_transcript(tmp_path / "t.jsonl", [
        entry("user", text, 1), queued(text, 2), entry("assistant", text, 3),
    ])
    turns = sa.read_claude_code(path)["turns"]
    assert [(t["role"], t["text"]) for t in turns] == [
        ("user", text), ("user", sa.QUEUED_NOTE + text), ("agent", text)]


def test_a_queued_relay_and_agent_message_do_not_swallow_a_real_answer(tmp_path):
    brief = '[T3 Code: the agent in T3 thread "abc" sent this message, not the user.]\nReview.'
    path = write_transcript(tmp_path / "t.jsonl", [
        queued(brief, 1),
        entry("user", '<agent-message from="peer">Reviewed</agent-message>', 2),
        entry("user", "Internal event", 3, rowSource="harness"),
        entry("user", [], 4, rowSource="harness", toolUseResult={"answers": {"Pick": "Blue"}}),
    ])
    turns = sa.read_claude_code(path)["turns"]
    assert [t["role"] for t in turns] == ["relay", "relay", "user"]
    assert turns[0]["text"] == brief and "Blue" in turns[2]["text"]
