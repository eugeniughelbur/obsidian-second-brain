#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""Report which architecture notes in a vault are stale against their codebase.

Read-only. Finds the notes /obsidian-architect wrote (type architecture-overview
and architecture-module), reads their `scanned-commit` and `codebase-path`, then
asks git (in the code repo, never in the vault) what changed since that commit.

Usage:
  python scripts/architect_staleness.py --vault ~/vault [--repo ~/code/proj] [--json]

Exit 0 always, except for wrong arguments (exit 2). An unknown commit or a
missing repo is reported as a status, never as a crash.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

SKIP_DIRS = {".git", ".trash", ".obsidian", "_export", "node_modules"}
KEY_RE = re.compile(r"^([A-Za-z0-9_-]+):\s*(.*?)\s*$")


def _frontmatter(path: Path) -> dict:
    """Top-level scalar frontmatter keys. Enough for the fields we read."""
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            head = fh.read(8192)
    except OSError:
        return {}
    lines = head.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    fm: dict = {}
    for line in lines[1:]:
        if line.strip() == "---":
            return fm
        m = KEY_RE.match(line)
        if m:
            fm[m.group(1)] = m.group(2).strip().strip("\"'")
    return {}


def find_notes(vault: Path) -> tuple[list[dict], list[dict]]:
    overviews: list[dict] = []
    modules: list[dict] = []
    for p in sorted(vault.rglob("*.md")):
        rel = p.relative_to(vault)
        if set(rel.parts) & SKIP_DIRS:
            continue
        fm = _frontmatter(p)
        kind = fm.get("type")
        if kind not in ("architecture-overview", "architecture-module"):
            continue
        entry = {
            "note": rel.as_posix(),
            "project": fm.get("project", ""),
            "scanned_commit": fm.get("scanned-commit", ""),
            "codebase_path": fm.get("codebase-path", ""),
            "module": fm.get("module", ""),
            "path": fm.get("path", "").replace("\\", "/").strip("/"),
        }
        (overviews if kind == "architecture-overview" else modules).append(entry)
    return overviews, modules


def _git(repo: Path, *args: str) -> tuple[int, str]:
    try:
        out = subprocess.run(
            ["git", "-C", str(repo), *args], capture_output=True, text=True,
            check=False, encoding="utf-8", errors="replace",
        )
    except OSError:
        return 127, ""
    return out.returncode, (out.stdout or "").strip()


def _scanned_modules(repo: Path) -> list[dict]:
    import architect_scan
    mods = architect_scan.propose_modules(repo, 200)
    return [m for m in mods if m["role_hint"] == "core"]


def check_overview(ov: dict, mods: list[dict], repo_arg: Path | None) -> dict:
    res: dict = {
        "note": ov["note"], "project": ov["project"],
        "scanned_commit": ov["scanned_commit"], "codebase_path": "",
        "status": "ok", "stale": False, "commits_since": None, "days_since": None,
        "stale_modules": [], "fresh_modules": [], "unmapped_changed_files": [],
        "new_modules": [], "vanished_modules": [],
    }
    repo_text = ov["codebase_path"]
    repo = Path(repo_text).expanduser() if repo_text else repo_arg
    if repo is None:
        res["status"] = "no-repo-path"
        return res
    res["codebase_path"] = str(repo)
    if not repo.is_dir():
        res["status"] = "missing-repo"
        return res
    commit = ov["scanned_commit"]
    if not commit:
        res["status"] = "no-scanned-commit"
        return res
    rc, _ = _git(repo, "rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}")
    if rc != 0:
        res["status"] = "unknown-commit"
        return res
    rc, _ = _git(repo, "merge-base", "--is-ancestor", commit, "HEAD")
    if rc != 0:
        res["status"] = "unknown-commit"
        return res

    _, count = _git(repo, "rev-list", "--count", f"{commit}..HEAD")
    res["commits_since"] = int(count) if count.isdigit() else None
    _, ts = _git(repo, "log", "-1", "--format=%ct", commit)
    if ts.isdigit():
        res["days_since"] = max(0, int((time.time() - int(ts)) // 86400))
    _, names = _git(repo, "diff", "--name-only", "--relative", commit, "HEAD")
    changed = sorted(n for n in names.splitlines() if n)

    claimed: set[str] = set()
    for m in sorted(mods, key=lambda x: x["path"]):
        if not m["path"]:
            continue
        under = [f for f in changed if f == m["path"] or f.startswith(m["path"] + "/")]
        claimed.update(under)
        label = m["module"] or m["path"]
        if under:
            res["stale_modules"].append(
                {"note": m["note"], "module": label, "path": m["path"], "changed_files": under})
        else:
            res["fresh_modules"].append(label)
    res["unmapped_changed_files"] = [f for f in changed if f not in claimed]

    known = {m["path"] for m in mods if m["path"]}
    current = {m["path"]: m["name"] for m in _scanned_modules(repo)}
    res["new_modules"] = sorted(p for p in current if p not in known)
    res["vanished_modules"] = sorted(p for p in known if p not in current)
    res["stale"] = bool(res["commits_since"]) or bool(res["new_modules"]) \
        or bool(res["vanished_modules"])
    return res


def build_report(vault: Path, repo_arg: Path | None) -> dict:
    overviews, modules = find_notes(vault)
    results = []
    for ov in overviews:
        mine = [m for m in modules if m["project"] == ov["project"]]
        if not mine and len(overviews) == 1:
            mine = modules
        results.append(check_overview(ov, mine, repo_arg))
    return {"vault": str(vault), "overviews": results}


def render_text(report: dict) -> str:
    if not report["overviews"]:
        return "No architecture notes found."
    lines: list[str] = []
    for ov in report["overviews"]:
        head = f"{ov['note']} (scanned {ov['scanned_commit'] or '?'})"
        if ov["status"] != "ok":
            lines.append(f"{head}: {ov['status']}")
            continue
        age = f"{ov['commits_since']} commits"
        if ov["days_since"] is not None:
            age += f", {ov['days_since']} days"
        lines.append(f"{head}: {'STALE' if ov['stale'] else 'current'} ({age} behind)")
        for sm in ov["stale_modules"]:
            files = sm["changed_files"]
            shown = ", ".join(files[:5]) + (f", +{len(files) - 5} more" if len(files) > 5 else "")
            lines.append(f"  stale: {sm['note']} - {shown}")
        for p in ov["new_modules"]:
            lines.append(f"  new module, no note: {p}")
        for p in ov["vanished_modules"]:
            lines.append(f"  module gone from code: {p}")
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="Report stale architecture notes.")
    ap.add_argument("--vault", required=True, help="vault root")
    ap.add_argument("--repo", help="code repo path, used when notes do not record one")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args(argv[1:])
    vault = Path(args.vault).expanduser().resolve()
    if not vault.is_dir():
        print(f"Not a directory: {vault}", file=sys.stderr)
        return 2
    repo = Path(args.repo).expanduser().resolve() if args.repo else None
    report = build_report(vault, repo)
    print(json.dumps(report, indent=2) if args.json else render_text(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
