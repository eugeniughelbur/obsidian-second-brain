# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""Write the `applies-when` lists that the benchmark's `--applies-when` corpus uses.

The hop set asks whether search can find a note from a task that never uses the
note's words. The write-time fix is the `applies-when` field in
`references/ai-first-rules.md`: the agent saving a note lists the situations it
applies to. Measuring that fix only means something if the lists are written
the way a saving agent would write them, which is from the note alone.

So each call hands a model exactly two things: the field's rules, cut verbatim
from `references/ai-first-rules.md`, and one canonical note as `corpus.py`
writes it. The model never sees the hop queries, their bridges, the other query
sets, or any other note. `prompt_for()` is the whole input, and a test checks
that no hop query or bridge text is in it.

The output is frozen in `applies_when.json` with the model, the date and a hash
of the rules text, so the measured corpus stays fixed. The rules are not tuned
against the results: write them, generate once, measure, report.

    uv run python scripts/eval/gen_applies_when.py --model sonnet

Needs the `claude` CLI, logged in. Each call runs with no tools, no MCP
servers, no hooks, no saved session, and an empty working directory.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import corpus  # noqa: E402

RULES_PATH = HERE.parents[1] / "references" / "ai-first-rules.md"
_START = "**Applies-when field"
_END = "Search reads the field"


def field_rules(path: Path = RULES_PATH) -> str:
    """The applies-when rules exactly as the spec states them.

    Stops before the paragraph on how search reads the field, which is about
    this project's search code and tells a saving agent nothing.
    """
    text = path.read_text(encoding="utf-8")
    start = text.index(_START)
    end = text.index(_END, start)
    return text[start:end].strip()


def prompt_for(topic: dict, rules: str) -> str:
    return (
        "You are saving a note to a personal knowledge vault. The vault's rules "
        "for the applies-when frontmatter field are below.\n\n"
        f"<rules>\n{rules}\n</rules>\n\n"
        "This is the note being saved:\n\n"
        f"<note>\n{corpus.canonical_note(topic)}</note>\n\n"
        "Reply with only the applies-when YAML block for this note: the line "
        "`applies-when:` and its items. No code fence, no other text."
    )


_ITEM = re.compile(r'^\s*-\s*"(.+)"\s*$')


def parse_items(reply: str) -> list[str]:
    """The quoted list items in a model reply. Raises if the shape is wrong."""
    items = [m.group(1) for m in map(_ITEM.match, reply.splitlines()) if m]
    if not 2 <= len(items) <= 5:
        raise ValueError(f"expected 2 to 5 quoted items, got {len(items)}: {reply!r}")
    return items


def ask(prompt: str, model: str) -> str:
    with tempfile.TemporaryDirectory() as empty:
        done = subprocess.run(
            ["claude", "-p", prompt, "--model", model, "--tools", "",
             "--no-session-persistence", "--strict-mcp-config",
             "--setting-sources", "project"],
            cwd=empty, capture_output=True, text=True, timeout=300, check=True,
        )
    return done.stdout


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="sonnet")
    ap.add_argument("--out", type=Path, default=corpus.APPLIES_WHEN_FILE)
    args = ap.parse_args(argv[1:])

    rules = field_rules()
    notes: dict[str, list[str]] = {}
    for t in corpus.TOPICS:
        notes[t["term"]] = parse_items(ask(prompt_for(t, rules), args.model))
        print(f"{t['title']}: {len(notes[t['term']])} items", file=sys.stderr)

    args.out.write_text(json.dumps({
        "model": args.model,
        "generated": date.today().isoformat(),
        "rules_sha256": hashlib.sha256(rules.encode("utf-8")).hexdigest()[:16],
        "notes": notes,
    }, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
