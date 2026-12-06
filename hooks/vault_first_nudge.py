#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""PreToolUse hook: remind the agent that OSB search beats grep inside the vault.

Plain grep, rg, find and Glob over a vault also match stale copies under
`_export/`, `.trash/` and backup folders, and an agent then quotes those as
fact. OSB search (MCP `obsidian_search` / `obsidian_read_note`, or
`scripts/vault_search.py`) skips them. This hook adds one short reminder, as
`additionalContext` next to the tool call, when a Grep, Glob or Bash call
searches the vault broadly.

Contract:
- It never blocks. It emits no permission decision and always exits 0.
- It fails open. Bad stdin, a missing field, an unreadable config or an
  unwritable state folder all end in silence.
- It speaks at most MAX_PER_SESSION times per session, tracked with one
  O_EXCL marker file per reminder so parallel tool calls cannot overshoot.
- OSB_VAULT_NUDGE=0 turns it off (environment or the toolkit config file).

Why PreToolUse and not PostToolUse: a grep with no match exits 1, which Claude
Code reports as a tool failure and routes to PostToolUseFailure, so a
PostToolUse hook would stay silent on exactly the empty searches where the
agent is most likely to go looking for a stale copy. PreToolUse always runs.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import osb_env  # noqa: E402  (depends on the sys.path insert above)

MAX_PER_SESSION = 3
STATE_MAX_AGE_SECONDS = 3 * 24 * 3600
OFF_VALUES = {"0", "false", "off", "no"}

SEARCH_TOOLS = {"Grep", "Glob", "Bash"}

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


# -- decision -----------------------------------------------------------------

def should_nudge(payload: dict, vault: str) -> bool:
    tool = payload.get("tool_name")
    ti = payload.get("tool_input")
    if tool not in SEARCH_TOOLS or not isinstance(ti, dict):
        return False
    cwd = payload.get("cwd") or str(Path.cwd())
    if not isinstance(cwd, str):
        return False
    vault = os.path.normcase(str(Path(vault).expanduser().resolve()))

    if tool == "Bash":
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


def claim_slot(session_id: str) -> bool:
    """Take one of the session's reminder slots. False when all are used."""
    sid = _sanitize(session_id)
    if not sid:
        return False
    folder = _state_dir()
    for n in range(1, MAX_PER_SESSION + 1):
        try:
            fd = os.open(folder / f"{sid}.{n}", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            continue
        os.close(fd)
        if n == 1:
            _prune(folder)
        return True
    return False


def reminder() -> str:
    root = os.environ.get("CLAUDE_PLUGIN_ROOT") or str(Path(__file__).resolve().parents[1])
    return (
        "This call searches the vault, and plain grep, rg, find and Glob also match "
        "stale copies under _export/, .trash/ and backup folders. "
        "OSB search skips those copies: use the MCP tools obsidian_search and "
        "obsidian_read_note, or run "
        f'`uv run --directory "{root}" python scripts/vault_search.py "<query>"`.'
    )


def main() -> int:
    try:
        if osb_env.env_value("OSB_VAULT_NUDGE").lower() in OFF_VALUES:
            return 0
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict) or payload.get("tool_name") not in SEARCH_TOOLS:
            return 0
        vault = osb_env.vault_path()
        if not vault or not should_nudge(payload, vault):
            return 0
        session_id = payload.get("session_id")
        if not isinstance(session_id, str) or not claim_slot(session_id):
            return 0
        sys.stdout.write(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "additionalContext": reminder(),
        }}))
    except Exception:  # noqa: BLE001 - fail open: a nudge must never break a tool call
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
