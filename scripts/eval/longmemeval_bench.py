# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""Score OSB's lexical search on LongMemEval, a public long-term memory benchmark.

Retrieval only: no LLM calls, no API keys, no cost. For each question the script
builds a throwaway vault with one markdown note per haystack session, runs the
shipped lexical search with the question text, and checks whether the sessions
that hold the evidence (answer_session_ids) come back in the top k.

Data: LongMemEval, "LongMemEval: Benchmarking Chat Assistants on Long-Term
Interactive Memory" (ICLR 2025), MIT license.
  https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned
The default file is the small "S" split, longmemeval_s_cleaned.json (about 277 MB,
500 questions, about 50 sessions each). It is downloaded on first use into
${XDG_CACHE_HOME:-~/.cache}/obsidian-second-brain/bench/. The file is treated as
untrusted data and is only ever parsed as JSON.

Metrics are session level, over questions that have evidence sessions:
  recall_any@k  share of questions with at least one evidence session in the top k
  recall_all@k  share of questions with every evidence session in the top k
  ndcg@10       binary-relevance NDCG over the top 10 sessions
Abstention questions (question_id ends in "_abs") have no answer in the history,
so they are left out of recall and counted on their own line.

Usage:
  uv run python scripts/eval/longmemeval_bench.py
  uv run python scripts/eval/longmemeval_bench.py --limit 50 --json out.json
  uv run python scripts/eval/longmemeval_bench.py --data path/to/local.json
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import sys
import tempfile
import urllib.request
from collections import OrderedDict
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "integrations" / "obsidian-mcp-server"))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import vault_ops  # noqa: E402  (depends on sys.path insert above)

DATA_URL = (
    "https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned"
    "/resolve/main/longmemeval_s_cleaned.json"
)
DATA_NAME = "longmemeval_s_cleaned.json"
DEFAULT_KS = (5, 10)
NDCG_K = 10
_DATE_RE = re.compile(r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})")


def cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "obsidian-second-brain" / "bench"


def download(dest: Path, url: str = DATA_URL) -> None:
    """Fetch the dataset to `dest` (atomic: writes a .part file, then renames)."""
    if not url.startswith("https://"):
        raise ValueError("refusing a non-https dataset URL")
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    print(f"Downloading {url}\n  to {dest}", file=sys.stderr)
    with urllib.request.urlopen(url, timeout=60) as resp, part.open("wb") as out:  # noqa: S310
        shutil.copyfileobj(resp, out, 1 << 20)
    part.replace(dest)


def load_dataset(path: Path) -> list[dict[str, Any]]:
    """Parse the file as JSON only and check it has the expected shape."""
    with path.open(encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, list):
        raise ValueError("dataset must be a JSON list of questions")
    need = ("question_id", "question_type", "question", "haystack_sessions",
            "haystack_session_ids", "answer_session_ids")
    for i, q in enumerate(data):
        if not isinstance(q, dict) or any(k not in q for k in need):
            raise ValueError(f"question {i} is missing one of: {', '.join(need)}")
    return data


def is_abstention(q: dict[str, Any]) -> bool:
    return str(q["question_id"]).endswith("_abs")


def _iso_date(raw: Any) -> str:
    m = _DATE_RE.search(str(raw or ""))
    return f"{int(m[1]):04d}-{int(m[2]):02d}-{int(m[3]):02d}" if m else "2023-01-01"


def _turn_text(turn: Any) -> str:
    if isinstance(turn, dict):
        return f"{turn.get('role', 'user')}: {turn.get('content', '')}"
    return str(turn)


def build_vault(folder: Path, q: dict[str, Any]) -> dict[str, str]:
    """Write one note per haystack session under `folder`.

    Note names and frontmatter ids are neutral (n000, s000) so that dataset ids
    such as "answer_xxx" cannot leak the gold sessions into the search text.
    Returns {vault-relative path: dataset session id}.
    """
    folder.mkdir(parents=True, exist_ok=True)
    dates = q.get("haystack_dates") or []
    mapping: dict[str, str] = {}
    for i, (sid, turns) in enumerate(zip(q["haystack_session_ids"], q["haystack_sessions"])):
        date = _iso_date(dates[i] if i < len(dates) else None)
        body = "\n\n".join(_turn_text(t) for t in turns)
        text = f"---\ndate: {date}\nsession_id: s{i:03d}\n---\n\n{body}\n"
        name = f"n{i:03d}.md"
        (folder / name).write_text(text, encoding="utf-8")
        mapping[f"{folder.name}/{name}"] = str(sid)
    return mapping


def rank_sessions(results: list[dict[str, Any]], mapping: dict[str, str]) -> list[str]:
    """Search results to a ranked, de-duplicated list of dataset session ids."""
    ranked: list[str] = []
    for r in results:
        sid = mapping.get(str(r.get("path", "")).replace("\\", "/"))
        if sid is not None and sid not in ranked:
            ranked.append(sid)
    return ranked


def score_question(ranked: list[str], gold: list[str], ks: tuple[int, ...]) -> dict[str, float]:
    """Hand-checkable per-question scores. `gold` must be non-empty."""
    gold_set = set(gold)
    out: dict[str, float] = {}
    for k in ks:
        top = set(ranked[:k])
        out[f"recall_any@{k}"] = 1.0 if top & gold_set else 0.0
        out[f"recall_all@{k}"] = 1.0 if gold_set <= top else 0.0
    dcg = sum(1.0 / math.log2(i + 2) for i, s in enumerate(ranked[:NDCG_K]) if s in gold_set)
    ideal = sum(1.0 / math.log2(i + 2) for i in range(min(len(gold_set), NDCG_K)))
    out[f"ndcg@{NDCG_K}"] = dcg / ideal if ideal else 0.0
    return out


def _mean(rows: list[dict[str, float]], keys: list[str]) -> dict[str, float]:
    return {k: sum(r[k] for r in rows) / len(rows) for k in keys} if rows else {}


def summarize(scored: list[tuple[str, dict[str, float]]], abstentions: int,
              no_gold: int, ks: tuple[int, ...]) -> dict[str, Any]:
    """Aggregate (question_type, scores) pairs overall and per question_type."""
    keys = [f"recall_any@{k}" for k in ks] + [f"recall_all@{k}" for k in ks] + [f"ndcg@{NDCG_K}"]
    by_type: OrderedDict[str, list[dict[str, float]]] = OrderedDict()
    for qtype, s in scored:
        by_type.setdefault(qtype, []).append(s)
    return {
        "scored": len(scored),
        "abstention_skipped": abstentions,
        "no_evidence_skipped": no_gold,
        "overall": _mean([s for _, s in scored], keys),
        "by_type": {
            t: {"n": len(rows), **_mean(rows, keys)} for t, rows in sorted(by_type.items())
        },
    }


def evaluate(data: list[dict[str, Any]], ks: tuple[int, ...] = DEFAULT_KS,
             limit: int | None = None, progress: bool = False) -> dict[str, Any]:
    """Run lexical search over the first `limit` questions and score them."""
    if limit is not None:
        data = data[:limit]
    limit_k = max(max(ks), NDCG_K)
    scored: list[tuple[str, dict[str, float]]] = []
    abstentions = no_gold = 0
    root = Path(tempfile.mkdtemp(prefix="osb-lme-"))
    old_env = os.environ.get("OBSIDIAN_VAULT_PATH")
    os.environ["OBSIDIAN_VAULT_PATH"] = str(root)
    try:
        for n, q in enumerate(data):
            if is_abstention(q):
                abstentions += 1
                continue
            gold = list(q["answer_session_ids"])
            if not gold:
                no_gold += 1
                continue
            for old in root.iterdir():
                shutil.rmtree(old, ignore_errors=True)
            mapping = build_vault(root / f"q{n:04d}", q)
            results = vault_ops.search(q["question"], limit=limit_k, semantic=False)
            ranked = rank_sessions(results, mapping)
            scored.append((str(q["question_type"]), score_question(ranked, gold, ks)))
            if progress and (n + 1) % 25 == 0:
                print(f"  {n + 1}/{len(data)} questions", file=sys.stderr)
    finally:
        if old_env is None:
            os.environ.pop("OBSIDIAN_VAULT_PATH", None)
        else:
            os.environ["OBSIDIAN_VAULT_PATH"] = old_env
        shutil.rmtree(root, ignore_errors=True)
    return summarize(scored, abstentions, no_gold, ks)


def format_table(summary: dict[str, Any], ks: tuple[int, ...]) -> str:
    cols = [f"recall_any@{k}" for k in ks] + [f"recall_all@{k}" for k in ks] + [f"ndcg@{NDCG_K}"]
    head = f"{'question_type':<28}{'n':>5}" + "".join(f"{c:>15}" for c in cols)
    lines = [head, "-" * len(head)]
    rows = [(t, v) for t, v in summary["by_type"].items()]
    rows.append(("ALL", {"n": summary["scored"], **summary["overall"]}))
    for name, v in rows:
        lines.append(f"{name:<28}{v['n']:>5}" + "".join(f"{v.get(c, 0.0):>15.3f}" for c in cols))
    lines.append(
        f"abstention questions skipped: {summary['abstention_skipped']}"
        + (f"; without evidence ids: {summary['no_evidence_skipped']}"
           if summary["no_evidence_skipped"] else "")
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data", type=Path, help="local LongMemEval JSON file (skips download)")
    ap.add_argument("--limit", type=int, help="only the first N questions")
    ap.add_argument("--k", type=int, nargs="+", default=list(DEFAULT_KS), dest="ks",
                    help="recall cutoffs (default: 5 10)")
    ap.add_argument("--json", type=Path, dest="json_out", help="write the summary as JSON")
    ap.add_argument("--mode", choices=["lexical"], default="lexical")
    args = ap.parse_args(argv)
    if any(k < 1 or k > 20 for k in args.ks):
        ap.error("--k values must be between 1 and 20 (the search cap)")
    path = args.data or cache_dir() / DATA_NAME
    if not path.exists():
        if args.data:
            ap.error(f"no such file: {path}")
        download(path)
    ks = tuple(sorted(set(args.ks)))
    summary = evaluate(load_dataset(path), ks, args.limit, progress=True)
    summary["mode"] = args.mode
    summary["ks"] = list(ks)
    print(format_table(summary, ks))
    if args.json_out:
        args.json_out.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
