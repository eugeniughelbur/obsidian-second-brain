#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""
upgrade_check.py - read-only report for /obsidian-upgrade.

Answers two questions as one JSON object:
1. How was the skill installed, and what would updating the code involve?
   plugin install   -> `/plugin update obsidian-second-brain` (this script cannot do it)
   git clone        -> `bash update.sh`, refused while the work tree is dirty
   copied dist      -> `bash scripts/update-vault-integration.sh`
2. Which sections of the vault's `_CLAUDE.md` are new or changed in
   `references/claude-md-template.md`? Sections only the user wrote are ignored,
   and sections that hold personal values (bracketed placeholders in the
   template) are listed as personalized, never as changed.

It never writes anything and never touches the network. `git fetch` runs only
when --fetch is passed. Without it, "behind" counts what the local copy of
origin already knows.

Usage:
    upgrade_check.py [--vault PATH] [--fetch]

The vault comes from --vault, else OBSIDIAN_VAULT_PATH (see osb_env.py).
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from osb_env import vault_path  # noqa: E402

SCHEMA = 1
SKILL_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_REL = "references/claude-md-template.md"
PLUGIN_UPDATE = "/plugin update obsidian-second-brain"
CLONE_UPDATE = "bash update.sh"
DIST_UPDATE = "bash scripts/update-vault-integration.sh --vault <vault>"
TEMPLATE_START = "# Claude Operating Manual"
# A bracketed placeholder such as [Full Name], but not a [[wikilink]].
PLACEHOLDER = re.compile(r"(?<!\[)\[[A-Za-z][^\[\]\n]*\](?!\])")
FENCE = re.compile(r"^\s*(```|~~~)")


def _git(root: Path, *args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True, text=True, timeout=timeout, env=env, check=False,
    )


def _is_under(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
    except (ValueError, OSError):
        return False
    return True


def _plugin_dirs(home: Path, env: dict) -> list[Path]:
    """Where Claude Code keeps plugins: ~/.claude/plugins, or under CLAUDE_CONFIG_DIR."""
    dirs = [home / ".claude" / "plugins"]
    config_dir = env.get("CLAUDE_CONFIG_DIR", "").strip()
    if config_dir:
        dirs.append(Path(config_dir).expanduser() / "plugins")
    return dirs


def detect_install_type(root: Path, vault: Path | None, home: Path, env: dict) -> str:
    """plugin, clone, copied_dist or unknown."""
    if env.get("CLAUDE_PLUGIN_ROOT", "").strip() or any(
            _is_under(root, d) for d in _plugin_dirs(home, env)):
        return "plugin"
    if (root / ".git").exists():
        return "clone"
    if vault is not None and _is_under(root, vault):
        return "copied_dist"
    return "unknown"


def clone_report(root: Path, fetch: bool) -> dict:
    info: dict = {"commit": None, "branch": None, "dirty": None, "fetched": False,
                  "behind": None, "ahead": None, "has_newer_commits": None}
    head = _git(root, "rev-parse", "HEAD")
    if head.returncode == 0:
        info["commit"] = head.stdout.strip()
    branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
    if branch.returncode == 0:
        info["branch"] = branch.stdout.strip()
    status = _git(root, "status", "--porcelain")
    if status.returncode == 0:
        info["dirty"] = bool(status.stdout.strip())
    if fetch:
        info["fetched"] = _git(root, "fetch", "origin").returncode == 0
    upstream = f"origin/{info['branch']}" if info["branch"] and info["branch"] != "HEAD" else None
    if upstream and _git(root, "rev-parse", "--verify", "--quiet", upstream).returncode == 0:
        counts = _git(root, "rev-list", "--left-right", "--count", f"HEAD...{upstream}")
        if counts.returncode == 0:
            ahead, behind = counts.stdout.split()
            info["ahead"], info["behind"] = int(ahead), int(behind)
            info["has_newer_commits"] = int(behind) > 0
    return info


def install_report(root: Path, vault: Path | None, fetch: bool,
                   home: Path | None = None, env: dict | None = None) -> dict:
    home = home or Path.home()
    env = os.environ if env is None else env
    kind = detect_install_type(root, vault, home, env)
    report: dict = {"type": kind, "update_path": None, "can_update": False, "refuse_reason": None}
    if kind == "plugin":
        report.update(update_path=PLUGIN_UPDATE, can_update=False,
                      refuse_reason="plugin installs update through Claude Code, not this script")
    elif kind == "clone":
        report.update(clone_report(root, fetch))
        report["update_path"] = CLONE_UPDATE
        if report["dirty"]:
            report["refuse_reason"] = "the clone has uncommitted changes; commit or stash them first"
        elif report["ahead"]:
            report["refuse_reason"] = "the clone has local commits origin lacks; update would merge, resolve by hand"
        else:
            report["can_update"] = True
    elif kind == "copied_dist":
        report.update(update_path=DIST_UPDATE, can_update=True)
    else:
        report["refuse_reason"] = "could not tell how the skill was installed"
    return report


def template_sections(template_text: str) -> list[tuple[str, str]]:
    """(heading, body) for each `## ` section of the _CLAUDE.md template block."""
    lines = template_text.splitlines()
    start = next((i for i, ln in enumerate(lines) if ln.startswith(TEMPLATE_START)), None)
    if start is None:
        return []
    end = max((i for i, ln in enumerate(lines) if ln.strip() == "```" and i > start), default=len(lines))
    return split_sections("\n".join(lines[start:end]))


def split_sections(text: str) -> list[tuple[str, str]]:
    sections: list[tuple[str, list[str]]] = []
    fenced = False
    for line in text.splitlines():
        if FENCE.match(line):
            fenced = not fenced
        if not fenced and line.startswith("## "):
            sections.append((line[3:].strip(), []))
        elif sections:
            sections[-1][1].append(line)
    return [(h, _clean("\n".join(body))) for h, body in sections]


def _clean(body: str) -> str:
    """Drop blank edges and the `---` rule that separates sections."""
    lines = [ln.rstrip() for ln in body.strip().splitlines()]
    while lines and lines[-1].strip() in ("", "---"):
        lines.pop()
    return "\n".join(lines)


def _key(heading: str) -> str:
    return " ".join(heading.casefold().split())


def claude_md_report(vault_text: str, template_text: str) -> dict:
    template = template_sections(template_text)
    mine = {_key(h): (h, b) for h, b in split_sections(vault_text)}
    wanted = {_key(h) for h, _ in template}
    new, changed, personalized = [], [], []
    for heading, body in template:
        found = mine.get(_key(heading))
        if found is None:
            new.append({"heading": heading, "body": body})
        elif PLACEHOLDER.search(body):
            personalized.append(heading)
        elif " ".join(found[1].split()) != " ".join(body.split()):
            diff = difflib.unified_diff(found[1].splitlines(), body.splitlines(),
                                        "vault", "template", lineterm="", n=1)
            changed.append({"heading": heading, "diff": "\n".join(diff)})
    user_only = [h for k, (h, _) in mine.items() if k not in wanted]
    return {"new_sections": new, "changed_sections": changed,
            "personalized_sections": personalized, "user_only_sections": user_only}


def vault_report(vault: Path | None, root: Path) -> dict:
    if vault is None or not vault.is_dir():
        return {"path": str(vault) if vault else None, "exists": False, "git_repo": False,
                "claude_md": {"present": False}}
    git = _git(vault, "rev-parse", "--is-inside-work-tree")
    report: dict = {"path": str(vault), "exists": True,
                    "git_repo": git.returncode == 0 and git.stdout.strip() == "true"}
    claude_md = vault / "_CLAUDE.md"
    template = root / TEMPLATE_REL
    if not claude_md.is_file():
        report["claude_md"] = {"present": False}
    elif not template.is_file():
        report["claude_md"] = {"present": True, "error": f"{TEMPLATE_REL} not found"}
    else:
        body = claude_md_report(claude_md.read_text(encoding="utf-8", errors="replace"),
                                template.read_text(encoding="utf-8", errors="replace"))
        report["claude_md"] = {"present": True, **body}
    return report


def build_report(root: Path, vault: Path | None, fetch: bool,
                 home: Path | None = None, env: dict | None = None) -> dict:
    return {"schema": SCHEMA, "skill_root": str(root), "fetch_requested": fetch,
            "install": install_report(root, vault, fetch, home, env),
            "vault": vault_report(vault, root)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--vault", help="vault path (default: OBSIDIAN_VAULT_PATH)")
    parser.add_argument("--fetch", action="store_true", help="run git fetch origin (network)")
    args = parser.parse_args(argv)
    raw = args.vault or vault_path()
    vault = Path(raw).expanduser() if raw else None
    print(json.dumps(build_report(SKILL_ROOT, vault, args.fetch), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
