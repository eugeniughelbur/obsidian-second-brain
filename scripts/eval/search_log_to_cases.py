# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""Turn the opt-in search log into a DRAFT retrieval cases file.

The log (see scripts/search_log.py) records what was searched and what came
back, not which note was right. So each case gets the top result as a
candidate answer and is marked "needs_review": true. retrieval_eval.py ignores
that field. Review every case and fix `gold` before trusting the scores.

    uv run python scripts/eval/search_log_to_cases.py [--out FILE] [--recent N]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import search_log  # noqa: E402

MIN_QUERY_CHARS = 3


def _norm(query: str) -> str:
    return " ".join(query.split()).casefold()


def build_cases(log_file: Path, recent: int) -> list[dict]:
    """Newest-first dedupe, then keep the most recent `recent`, oldest first."""
    entries = []
    for line in log_file.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            entries.append(json.loads(line))
        except ValueError:
            continue
    seen: set[str] = set()
    cases: list[dict] = []
    for e in reversed(entries):
        if not isinstance(e, dict) or not isinstance(e.get("query"), str):
            continue
        key = _norm(e["query"])
        top = e.get("top") or []
        if len(key) < MIN_QUERY_CHARS or key in seen or not top:
            continue
        seen.add(key)
        cases.append(
            {
                "q": " ".join(e["query"].split()),
                "gold": [top[0]],
                "title": Path(top[0]).stem,
                "needs_review": True,
            }
        )
        if len(cases) >= recent:
            break
    cases.reverse()
    return cases


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log", type=Path, default=None, help="Log file (default: the standard location)")
    parser.add_argument("--out", type=Path, default=Path("retrieval_cases.draft.jsonl"))
    parser.add_argument("--recent", type=int, default=50, help="Keep the newest N queries (default 50)")
    args = parser.parse_args(argv)
    log_file = args.log or search_log.log_path()
    if not log_file.exists():
        print(f"No search log at {log_file}. Set OSB_SEARCH_LOG=1 and search first.", file=sys.stderr)
        return 1
    cases = build_cases(log_file, max(1, args.recent))
    args.out.write_text(
        "".join(json.dumps(c, ensure_ascii=True) + "\n" for c in cases), encoding="utf-8"
    )
    print(f"Wrote {len(cases)} draft cases to {args.out}.")
    print("Review them: gold is only the top result the search returned, not a verified answer.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
