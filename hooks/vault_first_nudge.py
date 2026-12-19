#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""PreToolUse hook: remind the agent that OSB search beats grep inside the vault,
and that notes are written with Write or Edit, not through the shell.

Plain grep, rg, find and Glob over a vault also match stale copies under
`_export/`, `.trash/` and backup folders, and an agent then quotes those as
fact. OSB search (MCP `obsidian_search` / `obsidian_read_note`, or
`scripts/vault_search.py`) skips them. This hook adds one short reminder, as
`additionalContext` next to the tool call, when a Grep, Glob or Bash call
searches the vault broadly.

The write-time check, `validate-ai-first.sh`, runs only after the file tools
(Write, Edit, MultiEdit, NotebookEdit and create_file in `hooks.json`). A note
written through Bash (a heredoc, `>`, `>>`, `tee`, `cp`, `sed -i`) never reaches
it. So when a Bash call writes a markdown note the validator would check, this
hook adds a second reminder: use Write or Edit, or run `check_notes.py` on it.
Paths the validator skips (`raw/`, `Logs/`, boards, `index.md` ...) stay silent,
so the `/obsidian-ingest` raw capture and its `.tmp` rename never trigger it.

Codex sends the same payload for its shell tool (tool_name `Bash`,
`tool_input.command`, `cwd`), so `scripts/setup_codex_hooks.py` wires this hook
into Codex unchanged; there the write-time check runs after `apply_patch`.
Cursor runs this hook from the plugin's hooks.json (Third-Party Imports, on by
default) or from `scripts/setup_cursor_hooks.py`. It names its shell tool
`Shell`, also for a mapped Claude Code hook, and sends an empty `cwd`; its
commands run in the first workspace root, so that root stands in for the
working folder. Cursor passes the same `additionalContext`
reply to the agent from a `preToolUse` hook (checked live against
cursor-agent 2026.12.02).

Contract:
- It never blocks. It emits no permission decision and always exits 0.
- It fails open. Bad stdin, a missing field, an unreadable config or an
  unwritable state folder all end in silence.
- Each reminder speaks at most MAX_PER_SESSION times per session, tracked with
  one O_EXCL marker file per reminder so parallel tool calls cannot overshoot.
- OSB_VAULT_NUDGE=0 turns both off (environment or the toolkit config file).
  OSB_VAULT_WRITE_NUDGE=0 turns off only the write reminder.

Why PreToolUse and not PostToolUse: a grep with no match exits 1, which Claude
Code reports as a tool failure and routes to PostToolUseFailure, so a
PostToolUse hook would stay silent on exactly the empty searches where the
agent is most likely to go looking for a stale copy. PreToolUse always runs.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import osb_env  # noqa: E402  (depends on the sys.path insert above)

MAX_PER_SESSION = 3
STATE_MAX_AGE_SECONDS = 3 * 24 * 3600
OFF_VALUES = {"0", "false", "off", "no"}

SEARCH_TOOLS = {"Grep", "Glob", "Bash", "Shell"}
SHELL_TOOLS = {"Bash", "Shell"}  # Cursor names its shell tool Shell

GREP_NAMES = {"grep", "egrep", "fgrep", "rgrep"}
RG_NAMES = {"rg", "ag", "ack", "ack-grep"}
FIND_NAMES = {"find", "gfind"}
FD_NAMES = {"fd", "fdfind"}
WRAPPERS = {"sudo", "time", "env", "nohup", "command", "exec", "nice", "xargs",
            "builtin", "stdbuf", "timeout"}

# Options that take a separate value, so that value is not mistaken for a path.
SHORT_VALUE = {
    "grep": set("ABCmefdD"),
    "rg": set("ABCmefgGtTjrdMEp"),
    "fd": set("etEdScjo"),
}
LONG_VALUE = {
    "--include", "--exclude", "--exclude-dir", "--include-dir", "--file",
    "--regexp", "--max-count", "--after-context", "--before-context",
    "--context", "--glob", "--iglob", "--type", "--type-not", "--max-depth",
    "--min-depth", "--threads", "--replace", "--max-filesize", "--ignore-file",
    "--extension", "--size", "--sort", "--sortr", "--pre", "--type-add",
}
PATTERN_OPTIONS = {"--regexp", "--file"}
FIND_LEADING_FLAGS = {"-H", "-L", "-P", "-E", "-X", "-x", "-s"}
OPERATOR_CHARS = set("();<>|&")


# -- path helpers -------------------------------------------------------------

def _resolve(token: str, cwd: str) -> str:
    """Absolute, symlink-free, case-normalized form of a path token."""
    path = Path(os.path.expandvars(token)).expanduser()
    if not path.is_absolute():
        path = Path(cwd) / path
    return os.path.normcase(str(path.resolve()))


def _inside(path: str, vault: str) -> bool:
    return path == vault or path.startswith(vault.rstrip(os.sep) + os.sep)


def _hits_vault_dir(token: str, cwd: str, vault: str) -> bool:
    """True when the token names the vault or a place inside it that is not one file.

    A search pinned to a single existing file cannot pick up a stale copy, so it
    does not count. A path that does not exist yet (a glob, a new folder) does.
    """
    resolved = _resolve(token, cwd)
    return _inside(resolved, vault) and not Path(resolved).is_file()


# -- Bash command analysis ----------------------------------------------------

def _tokenize(command: str) -> list[str]:
    import shlex

    command = command.replace("\n", " ; ")
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        return list(lexer)
    except ValueError:
        return [t.strip("'\"") for t in command.split()]


def _segments(tokens: list[str]) -> list[tuple[list[str], bool]]:
    """Split a token stream into simple commands. The flag says "fed by a pipe"."""
    out: list[tuple[list[str], bool]] = []
    cur: list[str] = []
    piped = False
    skip_next = False
    for tok in tokens:
        if tok and set(tok) <= OPERATOR_CHARS:
            if "<" in tok or ">" in tok:
                if cur and cur[-1].isdigit():
                    cur.pop()  # the "2" of 2>/dev/null
                skip_next = True  # the redirect target is not an argument
                continue
            if cur:
                out.append((cur, piped))
            cur = []
            piped = tok in ("|", "|&")
            continue
        if skip_next:
            skip_next = False
            continue
        cur.append(tok)
    if cur:
        out.append((cur, piped))
    return out


def _unwrap(seg: list[str], piped: bool) -> tuple[str, list[str], bool]:
    """Strip env assignments and wrappers (sudo, env, xargs ...) off a command."""
    i = 0
    while i < len(seg):
        tok = seg[i]
        base = Path(tok).name.lower()
        if "=" in tok and tok.split("=", 1)[0].replace("_", "a").isalnum():
            i += 1
            continue
        if base in WRAPPERS:
            if base == "xargs":
                piped = True
            i += 1
            while i < len(seg) and (seg[i].startswith("-") or
                                    (base in ("timeout", "nice") and seg[i][:1].isdigit())):
                i += 1
            continue
        break
    if i >= len(seg):
        return "", [], piped
    name = Path(seg[i]).name.lower()
    if name.endswith(".exe"):
        name = name[:-4]
    return name, seg[i + 1:], piped


def _split_args(kind: str, name: str, args: list[str]) -> tuple[list[str], bool, bool]:
    """Positional arguments, whether the pattern came from an option, and whether
    a grep recursion flag was given."""
    short_value = SHORT_VALUE[kind]
    positional: list[str] = []
    pattern_opt = False
    recursive = False
    i = 0
    while i < len(args):
        tok = args[i]
        i += 1
        if tok == "--":
            positional.extend(args[i:])
            break
        if tok.startswith("--"):
            opt = tok.split("=", 1)[0]
            if opt in PATTERN_OPTIONS:
                pattern_opt = True
            if opt in ("--recursive", "--dereference-recursive"):
                recursive = True
            if "=" not in tok and opt in LONG_VALUE:
                if opt == "--directories" or i >= len(args):
                    continue
                i += 1
            continue
        if tok.startswith("-") and len(tok) > 1:
            letters = tok[1:]
            for pos, letter in enumerate(letters):
                if kind == "grep" and letter in "rR":
                    recursive = True
                if letter in short_value:
                    if letter in "ef":
                        pattern_opt = True
                    if letter == "d" and kind == "grep":
                        nxt = args[i] if pos == len(letters) - 1 and i < len(args) else ""
                        recursive = recursive or nxt == "recurse"
                    if pos == len(letters) - 1:
                        i += 1  # the value is the next token
                    break
            continue
        positional.append(tok)
    return positional, pattern_opt, recursive


def _segment_hits(name: str, args: list[str], cwd: str, piped: bool, vault: str) -> bool:
    if name == "git":
        i = 0
        git_cwd = cwd
        while i < len(args) and args[i].startswith("-"):
            if args[i] == "-C" and i + 1 < len(args):
                git_cwd = _resolve(args[i + 1], cwd)
                i += 2
            elif args[i] in ("-c", "--git-dir", "--work-tree", "--namespace"):
                i += 2
            else:
                i += 1
        if i >= len(args) or args[i] != "grep":
            return False
        positional, pattern_opt, _ = _split_args("grep", "grep", args[i + 1:])
        paths = positional if pattern_opt else positional[1:]
        if paths:
            return any(_hits_vault_dir(p, git_cwd, vault) for p in paths)
        return _inside(_resolve(".", git_cwd), vault)

    cwd_inside = _inside(_resolve(".", cwd), vault)

    if name in FIND_NAMES:
        rest = list(args)
        while rest and rest[0] in FIND_LEADING_FLAGS:
            rest.pop(0)
        operands = []
        for tok in rest:
            if tok.startswith("-") or tok in ("(", "!", ")"):
                break
            operands.append(tok)
        if operands:
            return any(_hits_vault_dir(p, cwd, vault) for p in operands)
        return cwd_inside

    if name in GREP_NAMES or name in RG_NAMES or name in FD_NAMES:
        kind = "grep" if name in GREP_NAMES else "fd" if name in FD_NAMES else "rg"
        if kind == "fd":
            # fd runs a command with -x / -X; what follows is not a search path.
            for stop in ("-x", "-X", "--exec", "--exec-batch"):
                if stop in args:
                    args = args[:args.index(stop)]
        positional, pattern_opt, recursive = _split_args(kind, name, args)
        paths = positional if pattern_opt and kind != "fd" else positional[1:]
        if name == "rgrep":
            recursive = True
        if paths:
            return any(_hits_vault_dir(p, cwd, vault) for p in paths)
        if kind == "grep":
            return recursive and cwd_inside  # no path and no -r reads stdin
        return cwd_inside and not piped
    return False


def _bash_hits_vault(command: str, cwd: str, vault: str) -> bool:
    for seg, piped in _segments(_tokenize(command)):
        name, args, piped = _unwrap(seg, piped)
        if not name:
            continue
        if name == "cd":
            target = next((a for a in args if not a.startswith("-")), "~")
            cwd = _resolve(target, cwd)
            continue
        if _segment_hits(name, args, cwd, piped, vault):
            return True
    return False


# -- Bash write analysis ------------------------------------------------------

# What the write-time validator skips (hooks/validate-ai-first.sh, "Skip
# non-first-class paths"). A shell write there loses no check, so it stays
# silent: that keeps the /obsidian-ingest raw/ capture and its .tmp rename quiet.
SKIP_DIRS = {"raw", "templates", "_export", ".obsidian", ".git", ".trash", ".claude",
             ".claude-memory", "boards", "Boards", "Logs"}
SKIP_FILES = {"_CLAUDE.md", "Home.md", "index.md", "log.md", "catchup.md"}

# Commands that write to a file named in their arguments, with the short options
# that take a separate value (so that value is not read as a path).
TOUCH_NAMES = {"touch": "dtrA", "truncate": "sr", "tee": ""}
COPY_NAMES = {"cp": "tS", "gcp": "tS", "mv": "tS", "gmv": "tS", "ln": "tS",
              "install": "mogtS", "ginstall": "mogtS"}
INPLACE_NAMES = {"sed": "efl", "gsed": "efl", "perl": "eEIMmx"}
COPY_LONG_VALUE = {"--target-directory", "--suffix", "--mode", "--owner", "--group"}

# Words that open or close a compound command: `{ f="$1.md"; ...` inside a shell
# function, `do printf ...` inside a loop. They are skipped to reach the command.
SHELL_KEYWORDS = {"{", "}", "then", "do", "done", "else", "elif", "if", "fi",
                  "while", "until", "!", "function"}

ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
VARIABLE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")
HEREDOC = re.compile(r"(?<!<)<<(?!<)(-?)\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")


def _strip_heredocs(command: str) -> str:
    """Drop here-document bodies: they are data, not commands or redirects."""
    out: list[str] = []
    pending: list[tuple[str, bool]] = []
    for line in command.split("\n"):
        if pending:
            delim, dash = pending[0]
            if (line.lstrip("\t") if dash else line) == delim:
                pending.pop(0)
            continue
        out.append(line)
        pending.extend((m.group(3), m.group(1) == "-") for m in HEREDOC.finditer(line))
    return "\n".join(out)


def _write_segments(tokens: list[str]) -> list[tuple[list[str], list[str]]]:
    """Split tokens into simple commands, each with its output-redirect targets."""
    out: list[tuple[list[str], list[str]]] = []
    words: list[str] = []
    targets: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        i += 1
        if tok and set(tok) <= OPERATOR_CHARS:
            if ">" in tok or "<" in tok:
                if words and words[-1].isdigit():
                    words.pop()  # the "2" of 2>file
                if i < len(tokens):
                    target = tokens[i]
                    i += 1
                    dup = tok.endswith(">&") and (target.isdigit() or target == "-")
                    if ">" in tok and not dup:
                        targets.append(target)
                continue
            if words or targets:
                out.append((words, targets))
            words, targets = [], []
            continue
        words.append(tok)
    if words or targets:
        out.append((words, targets))
    return out


def _expand(token: str, local: dict[str, str]) -> str:
    """Expand $NAME and ${NAME} set earlier in the same command; leave the rest."""
    return VARIABLE.sub(lambda m: local.get(m.group(1) or m.group(2), m.group(0)), token)


def _parse(args: list[str], value_letters: str,
           long_value: set[str] = frozenset()) -> tuple[list[str], dict[str, str], set[str]]:
    """Positional arguments, option values and the option letters seen."""
    positional: list[str] = []
    values: dict[str, str] = {}
    flags: set[str] = set()
    i = 0
    while i < len(args):
        tok = args[i]
        i += 1
        if tok == "--":
            positional.extend(args[i:])
            break
        if tok.startswith("--"):
            name, eq, val = tok.partition("=")
            flags.add(name)
            if eq:
                values[name] = val
            elif name in long_value and i < len(args):
                values[name] = args[i]
                i += 1
            continue
        if tok.startswith("-") and len(tok) > 1:
            letters = tok[1:]
            for pos, letter in enumerate(letters):
                flags.add(letter)
                if letter in value_letters:
                    if letters[pos + 1:]:
                        values[letter] = letters[pos + 1:]
                    elif i < len(args):
                        values[letter] = args[i]
                        i += 1
                    break
            continue
        positional.append(tok)
    return positional, values, flags


def _command_targets(name: str, args: list[str], cwd: str) -> list[str]:
    """Files a simple command writes, as absolute paths."""
    if name in TOUCH_NAMES:
        positional, _, _ = _parse(args, TOUCH_NAMES[name])
        return [_resolve(p, cwd) for p in positional if p]
    if name == "dd":
        return [_resolve(a[3:], cwd) for a in args if a.startswith("of=") and a[3:]]
    if name in COPY_NAMES:
        positional, values, flags = _parse(args, COPY_NAMES[name], COPY_LONG_VALUE)
        if name.endswith("install") and "d" in flags:
            return []  # install -d makes folders
        target_dir = values.get("t") or values.get("--target-directory")
        if target_dir:
            pairs = [(target_dir, src) for src in positional]
        elif len(positional) >= 2:
            pairs = [(positional[-1], src) for src in positional[:-1]]
        else:
            return []
        out = []
        for dest, src in pairs:
            path = _resolve(dest, cwd)
            if Path(path).is_dir() or dest.endswith(("/", os.sep)):
                path = str(Path(path) / os.path.normcase(Path(src).name))
            out.append(path)
        return out
    if name in INPLACE_NAMES:
        positional, values, flags = _parse(args, INPLACE_NAMES[name], {"--expression", "--file"})
        if "i" not in flags and "--in-place" not in flags:
            return []
        files = [p for p in positional if p]
        script_given = bool({"e", "E", "f", "--expression", "--file"} & set(values))
        if not script_given and files:
            files = files[1:]  # the first positional is the script
        return [_resolve(p, cwd) for p in files]
    return []


def _skip_key(part: str) -> str:
    return part.lower() if os.name == "nt" else part


def _is_checked_note(path: str, vault: str) -> bool:
    """True for a markdown file inside the vault that the validator would check."""
    if path == vault or not _inside(path, vault):
        return False
    parts = Path(path[len(vault.rstrip(os.sep)) + 1:]).parts
    if not parts[-1].lower().endswith(".md"):
        return False
    if _skip_key(parts[-1]) in {_skip_key(f) for f in SKIP_FILES}:
        return False
    if parts[0] == "logs" and len(parts) > 1:
        return False  # the operations log in lowercase; wiki/logs/ holds dev logs, checked
    skip_dirs = {_skip_key(d) for d in SKIP_DIRS}
    return not any(_skip_key(p) in skip_dirs for p in parts[:-1])


def _bash_writes_vault(command: str, cwd: str, vault: str) -> bool:
    local: dict[str, str] = {}
    for words, redirects in _write_segments(_tokenize(_strip_heredocs(command))):
        while words and words[0] in SHELL_KEYWORDS:
            words = words[1:]
        words = [_expand(w, local) for w in words]
        paths = [_resolve(_expand(t, local), cwd) for t in redirects]
        if words and all(ASSIGNMENT.match(w) for w in words):
            for w in words:
                key, _, value = w.partition("=")
                local[key] = value
            words = []
        name, args, _ = _unwrap(words, False) if words else ("", [], False)
        if name in ("export", "declare", "typeset", "local", "readonly"):
            for a in args:
                if ASSIGNMENT.match(a):
                    key, _, value = a.partition("=")
                    local[key] = value
        elif name == "cd":
            target = next((a for a in args if not a.startswith("-")), "~")
            cwd = _resolve(target, cwd)
        elif name:
            paths.extend(_command_targets(name, args, cwd))
        if any(_is_checked_note(p, vault) for p in paths):
            return True
    return False


# -- decision -----------------------------------------------------------------

def _payload_cwd(payload: dict):
    """The folder the tool call runs in.

    Claude Code and Codex send it as `cwd`. Cursor sends `cwd` empty: its
    shell runs in the first workspace root, and the hook itself runs from
    ~/.cursor/, so the process cwd would be wrong there.
    """
    cwd = payload.get("cwd")
    if cwd:
        return cwd
    ti = payload.get("tool_input")
    if isinstance(ti, dict) and isinstance(ti.get("cwd"), str) and ti["cwd"]:
        return ti["cwd"]
    roots = payload.get("workspace_roots")
    if isinstance(roots, list) and roots and isinstance(roots[0], str) and roots[0]:
        return roots[0]
    return os.environ.get("CURSOR_PROJECT_DIR") or str(Path.cwd())


def should_nudge(payload: dict, vault: str) -> bool:
    tool = payload.get("tool_name")
    ti = payload.get("tool_input")
    if tool not in SEARCH_TOOLS or not isinstance(ti, dict):
        return False
    cwd = _payload_cwd(payload)
    if not isinstance(cwd, str):
        return False
    vault = os.path.normcase(str(Path(vault).expanduser().resolve()))

    if tool in SHELL_TOOLS:
        command = ti.get("command")
        return isinstance(command, str) and _bash_hits_vault(command, cwd, vault)

    path = ti.get("path")
    if isinstance(path, str) and path.strip():
        return _hits_vault_dir(path.strip(), cwd, vault)
    if tool == "Glob":
        # No path: a pattern written as an absolute path says where it looks.
        pattern = ti.get("pattern")
        if isinstance(pattern, str) and Path(pattern).expanduser().is_absolute():
            static: list[str] = []
            for part in Path(pattern).expanduser().parts:
                if any(ch in part for ch in "*?[{"):
                    break
                static.append(part)
            if static and _hits_vault_dir(str(Path(*static)), cwd, vault):
                return True
    return _inside(_resolve(".", cwd), vault)


def should_write_nudge(payload: dict, vault: str) -> bool:
    """True when a shell call writes a note the write-time validator would check."""
    ti = payload.get("tool_input")
    if payload.get("tool_name") not in SHELL_TOOLS or not isinstance(ti, dict):
        return False
    command = ti.get("command")
    cwd = _payload_cwd(payload)
    if not isinstance(command, str) or not isinstance(cwd, str):
        return False
    vault = os.path.normcase(str(Path(vault).expanduser().resolve()))
    return _bash_writes_vault(command, cwd, vault)


# -- state and output ---------------------------------------------------------

def _state_dir() -> Path:
    path = osb_env.config_dir() / "vault-nudge"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _sanitize(session_id: str) -> str:
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in session_id)
    return safe.strip(".")[:80]


def _prune(folder: Path) -> None:
    cutoff = time.time() - STATE_MAX_AGE_SECONDS
    for entry in folder.iterdir():
        try:
            if entry.stat().st_mtime < cutoff:
                entry.unlink()
        except OSError:
            pass


def claim_slot(session_id: str, kind: str = "") -> bool:
    """Take one of the session's reminder slots. False when all are used.

    Each reminder kind has its own slots ("" for search, "w" for write), so a
    session that has heard three search reminders still hears a write one.
    """
    sid = _sanitize(session_id)
    if not sid:
        return False
    folder = _state_dir()
    for n in range(1, MAX_PER_SESSION + 1):
        try:
            fd = os.open(folder / f"{sid}.{kind}{n}", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            continue
        os.close(fd)
        if n == 1:
            _prune(folder)
        return True
    return False


def _toolkit_root() -> str:
    """Folder holding scripts/, for the commands the reminders print.

    Cursor exports CLAUDE_PLUGIN_ROOT for its own plugin hooks and it reaches
    user hooks too, set to some other plugin's folder (seen live: a Vercel
    plugin), so under Cursor this hook names its own folder instead.
    """
    if not os.environ.get("CURSOR_VERSION"):
        root = os.environ.get("CLAUDE_PLUGIN_ROOT")
        if root:
            return root
    return str(Path(__file__).resolve().parents[1])


def reminder() -> str:
    root = _toolkit_root()
    return (
        "This call searches the vault, and plain grep, rg, find and Glob also match "
        "stale copies under _export/, .trash/ and backup folders. "
        "OSB search skips those copies: use the MCP tools obsidian_search and "
        "obsidian_read_note, or run "
        f'`uv run --directory "{root}" python scripts/vault_search.py "<query>"`.'
    )


def write_reminder(vault: str) -> str:
    root = _toolkit_root()
    return (
        "This command writes a vault note through the shell, so the write-time check "
        "(validate-ai-first) will not run on it. Write notes with the file-edit tool "
        "(Write or Edit; apply_patch in Codex, Write in Cursor), or check the note afterwards with "
        f'`uv run --directory "{root}" python scripts/check_notes.py --path "{vault}" <note>`.'
    )


def main() -> int:
    try:
        if osb_env.env_value("OSB_VAULT_NUDGE").lower() in OFF_VALUES:
            return 0
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict) or payload.get("tool_name") not in SEARCH_TOOLS:
            return 0
        vault = osb_env.vault_path()
        session_id = payload.get("session_id")
        if not vault or not isinstance(session_id, str):
            return 0
        texts = []
        if (osb_env.env_value("OSB_VAULT_WRITE_NUDGE").lower() not in OFF_VALUES
                and should_write_nudge(payload, vault) and claim_slot(session_id, "w")):
            texts.append(write_reminder(vault))
        if should_nudge(payload, vault) and claim_slot(session_id):
            texts.append(reminder())
        if not texts:
            return 0
        sys.stdout.write(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "additionalContext": " ".join(texts),
        }}))
    except Exception:  # noqa: BLE001 - fail open: a nudge must never break a tool call
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
