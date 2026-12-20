# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""Score OSB's search on LongMemEval, a public long-term memory benchmark.

Retrieval only: no LLM calls, no API keys, no cost. For each question the script
builds a throwaway vault with one markdown note per haystack session, runs the
search with the question text, and checks whether the sessions that hold the
evidence (answer_session_ids) come back in the top k.

Three modes (--mode), the same labels as retrieval_eval.py:
  lexical   the shipped keyword search, semantic arm off (default)
  semantic  meaning-based search only: best-chunk cosine over local embeddings
            (semantic_search.py, model OBSIDIAN_EMBED_MODEL, default bge-m3)
  default   what search() ships: keyword search fused with the semantic arm
The two embedding modes need a local Ollama. Vectors are cached on disk by
model and text, so a session that recurs across questions is embedded once
and a second run reuses every vector. Expect about 90 minutes for split S on
a laptop the first time; M is roughly ten times that.

Data: LongMemEval, "LongMemEval: Benchmarking Chat Assistants on Long-Term
Interactive Memory" (ICLR 2025), MIT license.
  https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned
Two splits, both 500 questions:
  s  longmemeval_s_cleaned.json, about 277 MB, about 48 sessions per question (default)
  m  longmemeval_m_cleaned.json, about 2.7 GB, about 500 sessions per question
A split is downloaded on first use into
${XDG_CACHE_HOME:-~/.cache}/obsidian-second-brain/bench/. The file is treated as
untrusted data, only ever parsed as JSON, and read one question at a time, so the
M split never has to fit in memory at once.

Two protocols (--protocol):
  official  the default. Matches LongMemEval's own session-level retrieval code
            (src/retrieval/run_retrieval.py, eval_utils.py and
            src/evaluation/print_retrieval_metrics.py in the LongMemEval repo):
            each note holds only the user turns, an evidence session counts only
            if one of its user turns is marked has_answer, and questions left
            with no evidence session are skipped.
  osb       how OSB would store the chats: each note holds every turn, and every
            id in answer_session_ids counts as evidence.
Abstention questions (question_id ends in "_abs") are skipped in both.

Metrics, session level:
  recall_all@k  share of questions with every evidence session in the top k (headline)
  ndcg@10       binary-relevance NDCG over the top 10 sessions, with the official
                gain weights (headline)
  recall_any@k  share of questions with at least one evidence session in the top k

Usage:
  uv run python scripts/eval/longmemeval_bench.py
  uv run python scripts/eval/longmemeval_bench.py --limit 50 --json out.json
  uv run python scripts/eval/longmemeval_bench.py --data path/to/local.json
  uv run python scripts/eval/longmemeval_bench.py --split m
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import math
import os
import re
import shutil
import sys
import tempfile
import urllib.request
from array import array
from collections import OrderedDict
from collections.abc import Iterable, Iterator
from itertools import islice
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "integrations" / "obsidian-mcp-server"))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import vault_ops  # noqa: E402  (depends on sys.path insert above)

sys.path.insert(0, str(REPO_ROOT / "scripts" / "eval"))
import semantic_search  # noqa: E402  (depends on sys.path insert above)

DATA_BASE = "https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned/resolve/main/"
SPLITS = {"s": "longmemeval_s_cleaned.json", "m": "longmemeval_m_cleaned.json"}
DATA_NAME = SPLITS["s"]
DATA_URL = DATA_BASE + DATA_NAME
_CHUNK = 1 << 22  # 4 MB reads while streaming the dataset
PROTOCOLS = ("official", "osb")
MODES = ("lexical", "semantic", "default")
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


_NEED = ("question_id", "question_type", "question", "haystack_sessions",
         "haystack_session_ids", "answer_session_ids")


def iter_dataset(path: Path) -> Iterator[dict[str, Any]]:
    """Yield the questions one at a time, parsing the file as JSON only.

    The file must be one JSON list of question objects. Each object is decoded
    on its own, so memory holds one question plus a read buffer, never the
    whole file.
    """
    dec = json.JSONDecoder()
    with path.open(encoding="utf-8") as fh:
        buf, pos, eof = "", 0, False

        def fill() -> None:
            nonlocal buf, pos, eof
            chunk = fh.read(_CHUNK)
            eof = not chunk
            buf, pos = buf[pos:] + chunk, 0

        def peek() -> str:
            nonlocal pos
            while True:
                while pos < len(buf) and buf[pos].isspace():
                    pos += 1
                if pos < len(buf):
                    return buf[pos]
                if eof:
                    return ""
                fill()

        if peek() != "[":
            raise ValueError("dataset must be a JSON list of questions")
        pos += 1
        i = 0
        if peek() == "]":
            return
        while True:
            if peek() == "":
                raise ValueError("dataset ends before its closing bracket")
            try:
                q, end = dec.raw_decode(buf, pos)
            except json.JSONDecodeError:
                if eof:
                    raise ValueError(f"question {i} is not valid JSON") from None
                fill()
                continue
            if not isinstance(q, dict) or any(k not in q for k in _NEED):
                raise ValueError(f"question {i} is missing one of: {', '.join(_NEED)}")
            pos = end
            yield q
            i += 1
            nxt = peek()
            if nxt == ",":
                pos += 1
            elif nxt == "]":
                return
            else:
                raise ValueError(f"unexpected text after question {i - 1}")


def load_dataset(path: Path) -> list[dict[str, Any]]:
    """The whole dataset as a list (fine for S; use iter_dataset for M)."""
    return list(iter_dataset(path))


def is_abstention(q: dict[str, Any]) -> bool:
    return str(q["question_id"]).endswith("_abs")


def user_evidence_ids(q: dict[str, Any]) -> set[str]:
    """Session ids with a user turn marked has_answer: the official gold set."""
    out: set[str] = set()
    for sid, session in zip(q["haystack_session_ids"], q["haystack_sessions"]):
        for turn in session:
            if isinstance(turn, dict) and turn.get("role") == "user" and turn.get("has_answer"):
                out.add(str(sid))
                break
    return out


def _iso_date(raw: Any) -> str:
    m = _DATE_RE.search(str(raw or ""))
    return f"{int(m[1]):04d}-{int(m[2]):02d}-{int(m[3]):02d}" if m else "2023-01-01"


def _turn_text(turn: Any) -> str:
    if isinstance(turn, dict):
        return f"{turn.get('role', 'user')}: {turn.get('content', '')}"
    return str(turn)


def gold_sessions(q: dict[str, Any], protocol: str = "official") -> list[str]:
    """Evidence session ids for one question under the given protocol."""
    gold = [str(sid) for sid in q["answer_session_ids"]]
    if protocol == "official":
        evidence = user_evidence_ids(q)
        gold = [sid for sid in gold if sid in evidence]
    return gold


def build_vault(folder: Path, q: dict[str, Any], user_only: bool = False,
                name_by_content: bool = False) -> dict[str, str]:
    """Write one note per haystack session under `folder`.

    Note names and frontmatter ids are neutral (n000, s000) so that dataset ids
    such as "answer_xxx" cannot leak the gold sessions into the search text.
    `user_only` keeps only the user turns' text, as the official protocol does.
    `name_by_content` names each note after a hash of its body (h + 12 hex)
    instead of its position. The embedding modes use it: the note name goes
    into the embedded text, so a session that recurs at another position in
    another question keeps the same text and hits the vector cache. A hash of
    the body says nothing about which session holds the answer.
    Returns {vault-relative path: dataset session id}.
    """
    folder.mkdir(parents=True, exist_ok=True)
    dates = q.get("haystack_dates") or []
    mapping: dict[str, str] = {}
    for i, (sid, turns) in enumerate(zip(q["haystack_session_ids"], q["haystack_sessions"])):
        date = _iso_date(dates[i] if i < len(dates) else None)
        if user_only:
            body = "\n\n".join(str(t.get("content", "")) for t in turns
                               if isinstance(t, dict) and t.get("role") == "user")
        else:
            body = "\n\n".join(_turn_text(t) for t in turns)
        text = f"---\ndate: {date}\nsession_id: s{i:03d}\n---\n\n{body}\n"
        name = f"n{i:03d}.md"
        if name_by_content:
            stem = "h" + hashlib.sha1(body.encode("utf-8", "ignore")).hexdigest()[:12]
            name, dup = f"{stem}.md", 1
            while (folder / name).exists():  # the same session twice in one haystack
                dup += 1
                name = f"{stem}-{dup}.md"
        (folder / name).write_text(text, encoding="utf-8")
        mapping[f"{folder.name}/{name}"] = str(sid)
    return mapping


class VectorCache:
    """Note vectors on disk, keyed by model and the exact text embedded.

    One JSON line per note: {"k": key, "v": [base64 float32 chunk vectors]}.
    Append-only, so an interrupted run keeps what it embedded. Pass path=None
    for a cache that lives in memory only (the tests use that).
    """

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self.vecs: dict[str, list[list[float]]] = {}
        self.hits = self.misses = 0
        if path is not None and path.exists():
            with path.open(encoding="utf-8") as fh:
                for line in fh:
                    try:
                        row = json.loads(line)
                        self.vecs[row["k"]] = [_unpack(v) for v in row["v"]]
                    except (ValueError, KeyError, TypeError):
                        continue  # a torn last line from an interrupted run

    @staticmethod
    def key(model: str, header: str, text: str) -> str:
        return hashlib.sha1(f"{model}\0{header}\0{text}".encode("utf-8", "ignore")).hexdigest()

    def get(self, key: str) -> list[list[float]] | None:
        got = self.vecs.get(key)
        if got is None:
            self.misses += 1
        else:
            self.hits += 1
        return got

    def put(self, key: str, vecs: list[list[float]]) -> None:
        self.vecs[key] = vecs
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"k": key, "v": [_pack(v) for v in vecs]}) + "\n")


def _pack(vec: list[float]) -> str:
    return base64.b64encode(array("f", vec).tobytes()).decode("ascii")


def _unpack(raw: str) -> list[float]:
    out = array("f")
    out.frombytes(base64.b64decode(raw))
    return out.tolist()


def note_vectors(stem: str, text: str, cache: VectorCache) -> list[list[float]]:
    """Chunk vectors for one note, made the way semantic_search.build_index makes
    them (identity header, best-chunk vectors, identity-only fallback). An empty
    list means the note could not be embedded and stays out of the index."""
    header, body = semantic_search.prepare_note_text(stem, text)
    embed_text = body if body else header.strip()
    if not embed_text.strip():
        return []
    key = VectorCache.key(semantic_search.EMBED_MODEL, header, embed_text)
    vecs = cache.get(key)
    if vecs is not None:
        return vecs
    try:
        vecs = semantic_search.embed_note_chunks(embed_text, header=header)
    except Exception:
        try:
            vecs = [[round(x, 6) for x in semantic_search.embed(header.strip() or stem)]]
        except Exception:
            return []
    cache.put(key, vecs)
    return vecs


def build_semantic_index(folder: Path, cache: VectorCache) -> dict[str, Any]:
    """A semantic index for the notes in `folder`, in the shape build_index writes
    (format 2), with paths relative to the folder's parent (the vault root)."""
    notes: dict[str, Any] = {}
    for md in sorted(folder.glob("*.md")):
        text = md.read_text(encoding="utf-8")
        vecs = note_vectors(md.stem, text, cache)
        if vecs:
            notes[f"{folder.name}/{md.name}"] = {
                "hash": semantic_search._content_hash(text), "title": md.stem, "vecs": vecs,
            }
    return {"model": semantic_search.EMBED_MODEL, "format": 2, "notes": notes}


def rank_sessions(results: list[dict[str, Any]], mapping: dict[str, str]) -> list[str]:
    """Search results to a ranked, de-duplicated list of dataset session ids."""
    ranked: list[str] = []
    for r in results:
        sid = mapping.get(str(r.get("path", "")).replace("\\", "/"))
        if sid is not None and sid not in ranked:
            ranked.append(sid)
    return ranked


def _ndcg_weight(i: int) -> float:
    """Gain weight of rank i (0-based), as in LongMemEval's eval_utils.dcg: the
    first two ranks count in full, rank i >= 1 is divided by log2(i + 1)."""
    return 1.0 if i == 0 else 1.0 / math.log2(i + 1)


def score_question(ranked: list[str], gold: list[str], ks: tuple[int, ...]) -> dict[str, float]:
    """Hand-checkable per-question scores. `gold` must be non-empty."""
    gold_set = set(gold)
    out: dict[str, float] = {}
    for k in ks:
        top = set(ranked[:k])
        out[f"recall_any@{k}"] = 1.0 if top & gold_set else 0.0
        out[f"recall_all@{k}"] = 1.0 if gold_set <= top else 0.0
    dcg = sum(_ndcg_weight(i) for i, s in enumerate(ranked[:NDCG_K]) if s in gold_set)
    ideal = sum(_ndcg_weight(i) for i in range(min(len(gold_set), NDCG_K)))
    out[f"ndcg@{NDCG_K}"] = dcg / ideal if ideal else 0.0
    return out


def _mean(rows: list[dict[str, float]], keys: list[str]) -> dict[str, float]:
    return {k: sum(r[k] for r in rows) / len(rows) for k in keys} if rows else {}


def summarize(scored: list[tuple[str, dict[str, float]]], abstentions: int,
              no_gold: int, ks: tuple[int, ...], no_user_evidence: int = 0) -> dict[str, Any]:
    """Aggregate (question_type, scores) pairs overall and per question_type."""
    keys = [f"recall_any@{k}" for k in ks] + [f"recall_all@{k}" for k in ks] + [f"ndcg@{NDCG_K}"]
    by_type: OrderedDict[str, list[dict[str, float]]] = OrderedDict()
    for qtype, s in scored:
        by_type.setdefault(qtype, []).append(s)
    return {
        "scored": len(scored),
        "abstention_skipped": abstentions,
        "no_evidence_skipped": no_gold,
        "no_user_evidence_skipped": no_user_evidence,
        "overall": _mean([s for _, s in scored], keys),
        "by_type": {
            t: {"n": len(rows), **_mean(rows, keys)} for t, rows in sorted(by_type.items())
        },
    }


def evaluate(data: Iterable[dict[str, Any]], ks: tuple[int, ...] = DEFAULT_KS,
             limit: int | None = None, progress: bool = False,
             protocol: str = "official", mode: str = "lexical",
             cache: VectorCache | None = None) -> dict[str, Any]:
    """Run search over the first `limit` questions and score them.

    protocol "official" matches LongMemEval's own scoring (see the module
    docstring); "osb" keeps every turn and every answer session. mode is one
    of MODES; the embedding modes take vectors from `cache` (in memory if None).
    """
    if protocol not in PROTOCOLS:
        raise ValueError(f"protocol must be one of {', '.join(PROTOCOLS)}")
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}")
    embedded = mode != "lexical"
    if embedded and cache is None:
        cache = VectorCache(None)
    fallbacks = dropped = 0
    official = protocol == "official"
    if limit is not None:
        data = islice(data, limit)
    limit_k = max(max(ks), NDCG_K)
    scored: list[tuple[str, dict[str, float]]] = []
    abstentions = no_gold = no_user_evidence = 0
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
            if official:
                gold = gold_sessions(q, protocol)
                if not gold:
                    no_user_evidence += 1
                    continue
            for old in root.iterdir():
                if old.is_dir():
                    shutil.rmtree(old, ignore_errors=True)
                else:
                    old.unlink()
            folder = root / f"q{n:04d}"
            mapping = build_vault(folder, q, user_only=official, name_by_content=embedded)
            if not embedded:
                results = vault_ops.search(q["question"], limit=limit_k, semantic=False)
            else:
                index = build_semantic_index(folder, cache)
                dropped += len(mapping) - len(index["notes"])
                if mode == "semantic":
                    results = semantic_search.semantic_search(q["question"], index, limit=limit_k)
                else:
                    (root / semantic_search.INDEX_FILE).write_text(
                        json.dumps(index), encoding="utf-8")
                    vault_ops._INDEX_CACHE.clear()  # never serve the last question's index
                    fell: list[str] = []
                    results = vault_ops.search(q["question"], limit=limit_k, semantic=True,
                                               on_semantic_fallback=fell.append)
                    fallbacks += bool(fell)
            ranked = rank_sessions(results, mapping)
            scored.append((str(q["question_type"]), score_question(ranked, gold, ks)))
            if progress and (n + 1) % 25 == 0:
                extra = (f", vectors cached {cache.hits} / embedded {cache.misses}"
                         if embedded else "")
                print(f"  {n + 1} questions{extra}", file=sys.stderr, flush=True)
    finally:
        if old_env is None:
            os.environ.pop("OBSIDIAN_VAULT_PATH", None)
        else:
            os.environ["OBSIDIAN_VAULT_PATH"] = old_env
        shutil.rmtree(root, ignore_errors=True)
    summary = summarize(scored, abstentions, no_gold, ks, no_user_evidence)
    summary["protocol"] = protocol
    summary["mode"] = mode
    if embedded:
        summary["embed_model"] = semantic_search.EMBED_MODEL
        summary["notes_not_embedded"] = dropped
    if mode == "default":
        summary["semantic_fallbacks"] = fallbacks
    return summary


def format_table(summary: dict[str, Any], ks: tuple[int, ...]) -> str:
    cols = [f"recall_all@{k}" for k in ks] + [f"ndcg@{NDCG_K}"] + [f"recall_any@{k}" for k in ks]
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
        + (f"; no user has_answer evidence: {summary['no_user_evidence_skipped']}"
           if summary.get("no_user_evidence_skipped") else "")
    )
    lines.append(f"protocol: {summary.get('protocol', 'official')}. Headline, as in LongMemEval's "
                 "own scoring: recall_all@k and ndcg@10.")
    mode = summary.get("mode", "lexical")
    if mode != "lexical":
        lines.append(f"mode: {mode}, embeddings {summary.get('embed_model')}; notes not "
                     f"embedded: {summary.get('notes_not_embedded', 0)}"
                     + (f"; questions where fusion fell back to keywords: "
                        f"{summary.get('semantic_fallbacks', 0)}" if mode == "default" else ""))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data", type=Path, help="local LongMemEval JSON file (skips download)")
    ap.add_argument("--split", choices=sorted(SPLITS), default="s",
                    help="s: about 48 sessions per question (277 MB); m: about 500 (2.7 GB)")
    ap.add_argument("--protocol", choices=PROTOCOLS, default="official",
                    help="official: LongMemEval's own scoring (default); osb: every turn, every "
                         "answer session")
    ap.add_argument("--limit", type=int, help="only the first N questions")
    ap.add_argument("--k", type=int, nargs="+", default=list(DEFAULT_KS), dest="ks",
                    help="recall cutoffs (default: 5 10)")
    ap.add_argument("--json", type=Path, dest="json_out", help="write the summary as JSON")
    ap.add_argument("--mode", choices=MODES, default="lexical",
                    help="lexical: keyword search (default); semantic: local embeddings only; "
                         "default: keywords fused with embeddings, as search() ships")
    args = ap.parse_args(argv)
    if any(k < 1 or k > 20 for k in args.ks):
        ap.error("--k values must be between 1 and 20 (the search cap)")
    path = args.data or cache_dir() / SPLITS[args.split]
    if not path.exists():
        if args.data:
            ap.error(f"no such file: {path}")
        download(path, DATA_BASE + SPLITS[args.split])
    ks = tuple(sorted(set(args.ks)))
    cache = None
    if args.mode != "lexical":
        if not semantic_search.ollama_available():
            ap.error(f"--mode {args.mode} needs the local embedding runtime "
                     f"(Ollama at {semantic_search.OLLAMA_URL} with {semantic_search.EMBED_MODEL})")
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", semantic_search.EMBED_MODEL)
        cache = VectorCache(cache_dir() / f"vectors-{safe}.jsonl")
    summary = evaluate(iter_dataset(path), ks, args.limit, progress=True,
                       protocol=args.protocol, mode=args.mode, cache=cache)
    summary["split"] = "custom" if args.data else args.split
    summary["ks"] = list(ks)
    print(format_table(summary, ks))
    if args.json_out:
        args.json_out.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    if summary.get("semantic_fallbacks"):
        print(f"warning: fusion fell back to keywords on {summary['semantic_fallbacks']} "
              "questions; this row is not a clean default-mode number", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
