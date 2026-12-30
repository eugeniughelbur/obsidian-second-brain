#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""
vault_checkpoint.py - one-step undo for a command that rewrote many notes.

Commands and scheduled agents rewrite many vault notes in one run. This script
takes a snapshot of the vault before the run (`begin`) and after it (`end`),
and can put the vault back (`undo`) for every file the run touched.

Requirements: the vault lives inside a git repo. If it does not, every
subcommand prints one JSON line saying checkpoints were skipped and exits 0,
so a command never fails because of this script.

How it stays out of the way:
- Snapshots are commits on private refs, `refs/osb/checkpoints/<id>/before`
  and `.../after`. They never touch a branch, HEAD, the real index or the
  working tree. The snapshot is built in a throwaway copy of the index
  (GIT_INDEX_FILE) with git plumbing, so no user git hook runs.
- Only the vault folder counts. A vault that is a subfolder of a larger repo
  is fine: every diff and every restore is limited to it. `.obsidian/` is
  ignored because Obsidian rewrites its workspace files constantly.

Subcommands (all print JSON):
    begin --label <command>   snapshot before a run, print the id
    end <id>                  snapshot after the run
    list                      checkpoints, newest first
    show <id>                 files the run added, changed and deleted
    undo <id>                 dry run: what would be restored and what is refused
    undo <id> --apply         do it (a checkpoint of the current state is taken first)
    prune [--keep N]          keep the newest N checkpoints (default 30,
                              env OSB_CHECKPOINT_KEEP); `begin` runs it too

The vault comes from --vault, else OBSIDIAN_VAULT_PATH (see osb_env.py).
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from osb_env import env_value, vault_path  # noqa: E402

REF_ROOT = "refs/osb/checkpoints"
DEFAULT_KEEP = 30
EXCLUDE = ":(exclude).obsidian"
SKIP_MESSAGE = "vault is not a git repo, checkpoints skipped"

_GIT_ENV_DROP = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_COMMON_DIR",
    "GIT_LITERAL_PATHSPECS",
)


class CheckpointError(Exception):
    """A problem worth telling the caller about (unknown id, git failure)."""


@dataclass
class Ctx:
    vault: Path
    prefix: str


def _env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _GIT_ENV_DROP}
    env["GIT_TERMINAL_PROMPT"] = "0"
    if extra:
        env.update(extra)
    return env


def _git(
    cwd: Path,
    *args: str,
    stdin: bytes | None = None,
    env: dict[str, str] | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        # No user git hook may run: a reference-transaction or post-index-change
        # hook would otherwise fire on our private ref and index writes.
        ["git", "-c", f"core.hooksPath={os.devnull}", *args],
        cwd=cwd,
        input=stdin,
        capture_output=True,
        env=_env(env),
        check=False,
    )
    if check and proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip()
        raise CheckpointError(f"git {args[0]} failed: {err}")
    return proc


def detect(vault: Path) -> Ctx | None:
    """The git context for the vault, or None when it is not inside a repo."""
    if not vault.is_dir():
        return None
    try:
        inside = _git(vault, "rev-parse", "--is-inside-work-tree", check=False)
    except OSError:
        return None  # git is not installed
    if inside.returncode != 0 or inside.stdout.strip() != b"true":
        return None
    prefix = _git(vault, "rev-parse", "--show-prefix").stdout.decode("utf-8", "replace").strip()
    return Ctx(vault=vault.resolve(), prefix=prefix)


# --------------------------------------------------------------------- snapshots


def _build_tree(ctx: Ctx) -> str:
    """Tree of the vault's current files, built without touching the real index."""
    index_path = Path(
        _git(ctx.vault, "rev-parse", "--path-format=absolute", "--git-path", "index")
        .stdout.decode("utf-8", "replace")
        .strip()
    )
    # Inside the git dir so a split index can still find its shared file.
    fd, tmp_name = tempfile.mkstemp(prefix="osb-index-", dir=index_path.parent)
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        if index_path.is_file():
            shutil.copy2(index_path, tmp)  # keep the mtime: git's racy-stat check needs it
        else:
            tmp.unlink()  # an empty file is not a valid index; let git create one
        env = {"GIT_INDEX_FILE": str(tmp)}
        _git(ctx.vault, "add", "-A", "--", ".", EXCLUDE, env=env)
        return _git(ctx.vault, "write-tree", env=env).stdout.decode().strip()
    finally:
        for leftover in (tmp, tmp.with_name(tmp.name + ".lock")):
            try:
                leftover.unlink()
            except OSError:
                pass


def _commit(ctx: Ctx, tree: str, message: str) -> str:
    ident = {
        "GIT_AUTHOR_NAME": "osb-checkpoint",
        "GIT_AUTHOR_EMAIL": "osb-checkpoint@localhost",
        "GIT_COMMITTER_NAME": "osb-checkpoint",
        "GIT_COMMITTER_EMAIL": "osb-checkpoint@localhost",
    }
    out = _git(
        ctx.vault,
        "-c",
        "commit.gpgsign=false",
        "commit-tree",
        tree,
        "-m",
        message,
        env=ident,
    )
    return out.stdout.decode().strip()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _message(kind: str, label: str, ctx: Ctx, when: datetime) -> str:
    label = " ".join(label.split()) or "manual"
    return (
        f"osb checkpoint {kind}\n\n"
        f"label: {label}\n"
        f"vault: {ctx.prefix}\n"
        f"time: {when.strftime('%Y-%m-%dT%H:%M:%SZ')}\n"
    )


def _ref(cp_id: str, kind: str) -> str:
    return f"{REF_ROOT}/{cp_id}/{kind}"


def _ref_exists(ctx: Ctx, ref: str) -> bool:
    return _git(ctx.vault, "rev-parse", "--verify", "--quiet", ref, check=False).returncode == 0


def _new_id(ctx: Ctx, when: datetime) -> str:
    base = when.strftime("%Y%m%d-%H%M%S-") + f"{when.microsecond // 1000:03d}"
    cp_id = base
    while _ref_exists(ctx, _ref(cp_id, "before")):
        cp_id = f"{base}-{secrets.token_hex(1)}"
    return cp_id


def _meta(ctx: Ctx, ref: str) -> dict[str, str]:
    raw = _git(ctx.vault, "cat-file", "commit", ref).stdout.decode("utf-8", "replace")
    body = raw.split("\n\n", 1)[1] if "\n\n" in raw else ""
    meta: dict[str, str] = {}
    for line in body.splitlines():
        key, sep, value = line.partition(": ")
        if sep and key in ("label", "vault", "time"):
            meta[key] = value
    return meta


def _snapshot_before(ctx: Ctx, label: str) -> str:
    when = _now()
    cp_id = _new_id(ctx, when)
    commit = _commit(ctx, _build_tree(ctx), _message("before", label, ctx, when))
    _git(ctx.vault, "update-ref", _ref(cp_id, "before"), commit)
    return cp_id


def begin(ctx: Ctx, label: str) -> dict:
    cp_id = _snapshot_before(ctx, label)
    pruned = prune(ctx, _keep_default())["pruned"]
    return {"ok": True, "id": cp_id, "label": label, "pruned": pruned}


def end(ctx: Ctx, cp_id: str) -> dict:
    before = _require(ctx, cp_id, "before")
    label = _meta(ctx, before).get("label", "")
    when = _now()
    commit = _commit(ctx, _build_tree(ctx), _message("after", label, ctx, when))
    _git(ctx.vault, "update-ref", _ref(cp_id, "after"), commit)
    return {"ok": True, "id": cp_id}


def _require(ctx: Ctx, cp_id: str, kind: str) -> str:
    ref = _ref(cp_id, kind)
    if not _ref_exists(ctx, ref):
        raise CheckpointError(f"no checkpoint {cp_id!r} ({kind} snapshot missing)")
    return ref


# ------------------------------------------------------------------------ diffing


def _diff(ctx: Ctx, old: str, new: str) -> list[tuple[str, bytes, str, str]]:
    """(status, path, old_sha, new_sha) for files that differ, vault only."""
    out = _git(
        ctx.vault,
        "diff-tree",
        "-r",
        "-z",
        "--raw",
        "--no-abbrev",
        "--no-renames",
        "--relative",
        old,
        new,
        "--",
        ".",
        EXCLUDE,
    ).stdout
    parts = out.split(b"\0")
    rows = []
    i = 0
    while i + 1 < len(parts):
        meta = parts[i]
        if not meta.startswith(b":"):
            i += 1
            continue
        fields = meta[1:].decode().split()
        rows.append((fields[4][0], parts[i + 1], fields[2], fields[3]))
        i += 2
    return rows


def _sorted_names(rows, kinds: str) -> list[str]:
    return sorted(os.fsdecode(p) for s, p, _o, _n in rows if s in kinds)


def _summary(rows) -> dict:
    return {
        "added": _sorted_names(rows, "A"),
        "changed": _sorted_names(rows, "MTU"),
        "deleted": _sorted_names(rows, "D"),
    }


def _resolve_after(ctx: Ctx, cp_id: str) -> tuple[str, bool]:
    """The after snapshot, or a fresh tree of the working files if none exists.

    The second value is True for that fallback (the run never called `end`).
    """
    ref = _ref(cp_id, "after")
    if _ref_exists(ctx, ref):
        return ref, False
    return _build_tree(ctx), True


def show(ctx: Ctx, cp_id: str) -> dict:
    before = _require(ctx, cp_id, "before")
    after, fallback = _resolve_after(ctx, cp_id)
    meta = _meta(ctx, before)
    result = {
        "ok": True,
        "id": cp_id,
        "label": meta.get("label", ""),
        "time": meta.get("time", ""),
        "ended": not fallback,
        **_summary(_diff(ctx, before, after)),
    }
    if fallback:
        result["warning"] = _NO_END_WARNING
    return result


_NO_END_WARNING = (
    "this run never finished (no after snapshot); changes are measured against the "
    "current files, so edits you made since the run are included"
)


def _scan(ctx: Ctx) -> dict[str, dict]:
    """Every checkpoint of this vault, one git call: id -> {meta, has_after}."""
    fmt = "%(refname)%00%(contents)%01"
    out = _git(ctx.vault, "for-each-ref", f"--format={fmt}", REF_ROOT + "/").stdout
    found: dict[str, dict] = {}
    for record in out.decode("utf-8", "replace").split("\x01"):
        name, _, body = record.strip("\n").partition("\x00")
        parts = name[len(REF_ROOT) + 1 :].split("/")
        if len(parts) != 2:
            continue
        entry = found.setdefault(parts[0], {"meta": None, "has_after": False})
        if parts[1] == "after":
            entry["has_after"] = True
        elif parts[1] == "before":
            meta = {}
            for line in body.splitlines():
                key, sep, value = line.partition(": ")
                if sep and key in ("label", "vault", "time"):
                    meta[key] = value
            entry["meta"] = meta
    return {
        cp_id: e
        for cp_id, e in found.items()
        if e["meta"] is not None and e["meta"].get("vault", "") == ctx.prefix
    }


def _ids(ctx: Ctx) -> list[str]:
    return sorted(_scan(ctx), reverse=True)


def list_checkpoints(ctx: Ctx) -> dict:
    scan = _scan(ctx)
    items = []
    for cp_id in sorted(scan, reverse=True):
        meta, has_after = scan[cp_id]["meta"], scan[cp_id]["has_after"]
        changed = None
        if has_after:
            changed = len(_diff(ctx, _ref(cp_id, "before"), _ref(cp_id, "after")))
        items.append(
            {
                "id": cp_id,
                "label": meta.get("label", ""),
                "time": meta.get("time", ""),
                "has_after": has_after,
                "files_changed": changed,
            }
        )
    return {"ok": True, "checkpoints": items}


def _keep_default() -> int:
    raw = env_value("OSB_CHECKPOINT_KEEP")
    try:
        return max(0, int(raw)) if raw else DEFAULT_KEEP
    except ValueError:
        return DEFAULT_KEEP


def prune(ctx: Ctx, keep: int) -> dict:
    ids = _ids(ctx)
    doomed = ids[keep:]
    for cp_id in doomed:
        for kind in ("before", "after"):
            _git(ctx.vault, "update-ref", "-d", _ref(cp_id, kind), check=False)
    return {"ok": True, "kept": len(ids) - len(doomed), "pruned": sorted(doomed)}


# --------------------------------------------------------------------------- undo


def _current_hash(ctx: Ctx, rel: str) -> str | None:
    """Blob id the file would get if committed now (clean filters applied)."""
    full = ctx.vault / rel
    if full.is_symlink():
        target = os.fsencode(full.readlink())
        return _git(ctx.vault, "hash-object", "--stdin", stdin=target).stdout.decode().strip()
    if not full.is_file():
        return None
    out = _git(ctx.vault, "hash-object", f"--path={rel}", "--", rel)
    return out.stdout.decode().strip()


def _plan(ctx: Ctx, before: str, after: str) -> dict:
    restore: list[str] = []
    delete: list[str] = []
    refused: list[dict] = []
    already = 0
    for status, raw_path, old_sha, new_sha in _diff(ctx, before, after):
        rel = os.fsdecode(raw_path)
        now = _current_hash(ctx, rel)
        if status == "A":
            # The run created it; undo removes it, unless the user changed it since.
            if now is None:
                already += 1
            elif now == new_sha:
                delete.append(rel)
            else:
                refused.append({"path": rel, "reason": "edited after the run"})
        else:
            # Changed or deleted by the run; undo puts the old content back.
            if now == old_sha:
                already += 1
            elif status == "D" and now is not None:
                refused.append({"path": rel, "reason": "re-created after the run"})
            elif status != "D" and now != new_sha:
                reason = "deleted after the run" if now is None else "edited after the run"
                refused.append({"path": rel, "reason": reason})
            else:
                restore.append(rel)
    return {
        "restore": sorted(restore),
        "delete": sorted(delete),
        "refused": sorted(refused, key=lambda r: r["path"]),
        "already_matching": already,
    }


def _remove_empty_parents(ctx: Ctx, rel: str) -> None:
    parent = (ctx.vault / rel).parent
    while parent != ctx.vault and ctx.vault in parent.parents:
        try:
            parent.rmdir()
        except OSError:
            return
        parent = parent.parent


def undo(ctx: Ctx, cp_id: str, apply: bool) -> dict:
    before = _require(ctx, cp_id, "before")
    after, fallback = _resolve_after(ctx, cp_id)
    plan = _plan(ctx, before, after)
    result = {"ok": True, "id": cp_id, "applied": False, "fallback": fallback, **plan}
    if fallback:
        result["warning"] = _NO_END_WARNING
    if not apply:
        result["note"] = "dry run: nothing changed, re-run with --apply to restore"
        return result

    keep = _keep_default()
    if keep == 0:
        raise CheckpointError("Set OSB_CHECKPOINT_KEEP to at least 1 for a safety checkpoint")

    # The oldest checkpoint may be our restore source. Prune only after undo succeeds.
    safety = _snapshot_before(ctx, f"undo-{cp_id}")
    try:
        if plan["restore"]:
            paths = b"\0".join(os.fsencode(p) for p in plan["restore"])
            _git(
                ctx.vault,
                "--literal-pathspecs",
                "restore",
                f"--source={before}",
                "--worktree",
                "--pathspec-from-file=-",
                "--pathspec-file-nul",
                stdin=paths,
            )
        for rel in plan["delete"]:
            try:
                (ctx.vault / rel).unlink()
            except FileNotFoundError:
                pass
            _remove_empty_parents(ctx, rel)
    finally:
        end(ctx, safety)
    prune(ctx, keep)
    result["applied"] = True
    result["undo_checkpoint"] = safety
    return result


# ---------------------------------------------------------------------------- cli


def _emit(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Snapshot and undo for vault-rewriting commands.")
    ap.add_argument("--vault", help="vault path (default: OBSIDIAN_VAULT_PATH)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("begin", help="snapshot before a run")
    b.add_argument("--label", default="manual", help="the command name, for the list")
    e = sub.add_parser("end", help="snapshot after a run")
    e.add_argument("id")
    sub.add_parser("list", help="recent checkpoints, newest first")
    s = sub.add_parser("show", help="files a run touched")
    s.add_argument("id")
    u = sub.add_parser("undo", help="dry run by default")
    u.add_argument("id")
    u.add_argument("--apply", action="store_true", help="actually restore")
    p = sub.add_parser("prune", help="keep the newest N checkpoints")
    p.add_argument("--keep", type=int, default=None)
    return ap


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    args = _build_parser().parse_args(argv)
    raw = args.vault or vault_path()
    ctx = detect(Path(raw).expanduser()) if raw else None
    if ctx is None:
        message = SKIP_MESSAGE if raw else "no vault configured, checkpoints skipped"
        _emit({"ok": True, "skipped": True, "message": message, "id": None})
        return 0

    soft = args.cmd in ("begin", "end", "prune")  # never block the calling command
    try:
        if args.cmd == "begin":
            _emit(begin(ctx, args.label))
        elif args.cmd == "end":
            _emit(end(ctx, args.id))
        elif args.cmd == "list":
            _emit(list_checkpoints(ctx))
        elif args.cmd == "show":
            _emit(show(ctx, args.id))
        elif args.cmd == "undo":
            _emit(undo(ctx, args.id, args.apply))
        else:
            keep = _keep_default() if args.keep is None else max(0, args.keep)
            _emit(prune(ctx, keep))
    except (CheckpointError, OSError) as exc:
        _emit({"ok": False, "error": str(exc), "id": None})
        return 0 if soft else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
