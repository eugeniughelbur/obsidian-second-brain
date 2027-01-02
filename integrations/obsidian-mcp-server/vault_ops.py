# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""Vault operations for the Obsidian Second Brain MCP server.

Pure stdlib, no MCP dependency, so the logic is unit-testable on its own. The
MCP wiring in `server.py` is a thin layer over these functions.

Every write follows the AI-first rule (references/ai-first-rules.md): frontmatter
with type/date/tags/ai-first, a `## For future agent` preamble, and a
`source: mcp` marker so notes added through the connector are distinguishable.
"""

from __future__ import annotations

import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import unicodedata
import urllib.request
from collections import OrderedDict
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath
from threading import Lock
from typing import Any, Callable, Dict, List, Optional

_VAULT_ENV = "OBSIDIAN_VAULT_PATH"

# Notes added via the connector land here, separate from hand-authored notes.
_NOTES_DIR = "Inbox"

# Never scanned during search (config, vcs, immutable sources, exports). `.claude`
# is a vault-local agent config dir (CLAUDE.md, commands, settings) - its markdown
# is not vault content and would inflate every result (see issue #80).
# Canonical skip set for the WHOLE search stack: semantic_search.py imports it
# and retrieval_eval.py consults it, so lexical scan, semantic index, and eval
# all search the same universe (stress-test fix 10/24).
# Mirrors scripts/vault_scan.BASE_EXCLUDE_DIRS. Kept as a literal because this
# module ships standalone in the MCP server and must not import from scripts/.
# tests/test_exclude_policy.py pins the two together so they cannot drift again.
_SKIP_DIRS = {".obsidian", ".git", ".trash", "_trash", ".claude", "_export",
              "templates", "node_modules", ".agents", ".codex", ".gemini",
              ".opencode", "__pycache__"}

# Directories no write tool may touch. `raw/` holds original sources the skill
# treats as immutable, and `templates` needs to match the conventional capital-T
# `Templates/` a bootstrapped vault actually creates - the old guard compared a
# lowercase set against un-lowercased path parts, so it never matched.
_PROTECTED_WRITE_DIRS = _SKIP_DIRS | {"raw"}

# Operational logs and immutable raw sources are rarely the *answer* to a query:
# they are long and term-dense, so without a penalty they dominate term-frequency
# ranking and bury short canonical notes (measured: 0% recall@10 before this - see
# scripts/eval/retrieval_eval.py). De-weight them so they stay findable but cannot
# outrank a real wiki note on equal terms.
# Common function words carry no retrieval signal but recur thousands of times in
# long notes, so without filtering they let any long note outscore the right one on
# "the/what/status" alone (measured: a query like "what is the status of X" returned
# 10 meeting notes, none the target). Drop them from query terms before scoring.
_STOPWORDS = frozenset(
    "the a an and or but of to for in on at by with from as is are was were be been "
    "being do does did doing have has had this that these those it its their there here "
    "what when where who whom which why how whose will would can could should may might "
    "i you he she we they me him her us them my your his our about into over under than "
    "then so if not no yes all any some more most other into out up down off again".split()
)

# CJK ideographs and kana/hangul are all Python `\w`, so `\W+` never splits a
# Chinese/Japanese/Korean phrase and the English `len > 2` noise filter then
# discards the result - a 2-char CJK word is a full word, not noise (issue #159).
# Match CJK runs explicitly so they can be indexed as overlapping character
# bigrams (unigram when the run is a single char) instead of being dropped.
_CJK_CLASS = (
    r"\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7af\uff66-\uff9d"
)
_CJK_RE = re.compile(f"[{_CJK_CLASS}]+")
# Extra East Asian `\w` ranges (Hangul Jamo for macOS NFD filenames, compat Jamo,
# Bopomofo, iteration/repeat marks, halfwidth Hangul, CJK Ext-B..I) excluded from
# title word boundaries only so `_query_terms()` bigram splitting stays unchanged.
_EXTRA_EAST_ASIAN_CLASS = (
    r"\u1100-\u11ff\u3005\u3031-\u3035\u3100-\u312f\u3130-\u318f\u31a0-\u31bf"
    r"\u31f0-\u31ff\ua960-\ua97f\ud7b0-\ud7ff\uffa0-\uffdc\U00020000-\U000323af"
)
# Python's `\b` treats `_` and CJK characters as word characters, so `\bdocker`
# misses CJK-adjacent ASCII and `\bmemory` misses `agent_memory`. Excluding only
# non-CJK word letters/digits keeps those boundaries clean (issue #519).
_NON_CJK_WORD_CHAR = rf"[^\W_{_CJK_CLASS}{_EXTRA_EAST_ASIAN_CLASS}]"


def _query_terms(query: str, *, drop_stopwords: bool = True) -> List[str]:
    """Split a query into search terms, CJK-aware.

    Latin/ASCII tokens keep the English rule (len > 2, minus stopwords) - two
    letters there is noise. CJK runs are indexed as overlapping character bigrams
    (`知識管理` -> 知識, 識管, 管理), with a lone character kept as a unigram, so a
    2-char word like 系統 survives and a reordered phrase still overlaps. Order is
    preserved and duplicates removed so scoring is stable."""
    q = query.lower()
    terms: List[str] = []
    for run in _CJK_RE.findall(q):
        if len(run) == 1:
            terms.append(run)
        else:
            terms.extend(run[i:i + 2] for i in range(len(run) - 1))
    non_cjk = _CJK_RE.sub(" ", q)
    for t in re.split(r"\W+", non_cjk):
        if len(t) > 2 and (not drop_stopwords or t not in _STOPWORDS):
            terms.append(t)
    seen: set = set()
    out: List[str] = []
    for t in terms:
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return out


def _title_term_pattern(term: str) -> Optional[re.Pattern[str]]:
    """Build a word-start matcher (up to 3 trailing word chars) for a title term.

    Returns None for empty terms or terms containing CJK characters, which stay
    on substring counting so bigram overlap continues to work.
    """
    if not term or _CJK_RE.search(term):
        return None
    if not term.isascii():
        term = unicodedata.normalize("NFC", term)
    w = _NON_CJK_WORD_CHAR
    return re.compile(rf"(?<!{w}){re.escape(term)}{w}{{0,3}}(?!{w})")


def _count_title_term(
    title_low: str,
    term: str,
    pattern: Optional[re.Pattern[str]],
) -> int:
    """Count title matches for a term using word-start matching on non-CJK terms."""
    if not term:
        return 0
    if pattern is None:
        return title_low.count(term)
    if not term.isascii():
        term = unicodedata.normalize("NFC", term)
    if not title_low.isascii():
        title_low = unicodedata.normalize("NFC", title_low)
    if term not in title_low:
        return 0
    return len(pattern.findall(title_low))


_SEARCH_DEWEIGHT_PREFIXES = ("raw/",)
_SEARCH_DEWEIGHT_FILES = {"log.md"}
# Tunable so retrieval changes can be A/B-measured (set to 1.0 to disable the penalty).
_SEARCH_DEWEIGHT_FACTOR = float(os.environ.get("OBSIDIAN_SEARCH_DEWEIGHT") or "0.15")
# Type-aware volume (stress-test fix 13/24): term-dense operational logs took #1
# on 7 of 12 audit queries, burying canonical notes. Log-ish notes fade to 0.5 -
# a moderator, not a mute: they lose ties against canon but still win when they
# are genuinely the best match. Entity dossiers (person, company, tool) get a
# modest boost (#302).
_SEARCH_LOG_WEIGHT = float(os.environ.get("OBSIDIAN_SEARCH_LOG_WEIGHT") or "0.5")
_SEARCH_ENTITY_BOOST = float(os.environ.get("OBSIDIAN_SEARCH_ENTITY_BOOST") or "1.5")
_LOG_TYPES = {"log", "dev-log", "daily", "worklog"}
_ENTITY_TYPES = {"person", "company", "tool", "entity"}
_LOG_FOLDERS = {"logs", "daily", "dev logs"}
# Freshness (stress-test fix 15/24): a "what is CURRENT" query ranked a
# superseded/declined note above the one that still holds. Two levers, lexical arm only (the
# semantic arm rejected additive nudges by measurement in fix 13):
# - a recency band: old notes lose near-ties, gently always, strongly when the
#   query itself asks about the present (current/now/still/today/latest)
# - a status fade: notes whose OWN metadata says they no longer hold
#   (superseded/declined/archived/parked/on-hold...) step back
_STALE_STATUSES = {"superseded", "declined", "rejected", "archived", "obsolete",
                   "cancelled", "closed", "parked", "inactive", "done"}
_STATUS_RE = re.compile(r"(?m)^status:\s*['\"]?([A-Za-z0-9_-]+)")
# The supersedes REVERSE edge (fork-insights round 2, the local-first memory
# fork): when ADR A declares `supersedes: "[[B]]"`, B should fade even if B's
# own status was never updated - the exact "vault forgot to update the old
# note" failure the freshness policy warns about. Checked within the candidate
# set only (both notes compete on the same query), so it stays O(results).
_WIKILINK_TARGET_RE = re.compile(r"\[\[([^\]|#]+)")
# Typed-edge supersession (#408). A note states "I replace that one" either as
# the legacy top-level `supersedes:` scalar or as a `relations:` block - and it
# states "I was replaced" as `relations.superseded_by:`. The rerank read only the
# scalar, so a note whose own frontmatter said it had been superseded kept
# ranking above the note that replaced it, which is the exact stale-answer
# failure the freshness policy exists to prevent. `vault_ops.py` ships standalone
# inside the MCP server, so this parse is local instead of importing
# scripts/link_graph.py; it reads the same shapes that graph parser does (block
# style, list or inline array, plus the legacy scalars), so a note the health
# lint accepts as a typed edge is a note the rerank honours.
_EDGE_KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*):[ \t]*(.*)$")
# One relation type's array inside an inline `relations: {...}` mapping.
_INLINE_EDGE_RE = r"(?:^|[{{,])\s*{key}:\s*\[(.*?)\](?=\s*[,}}]|\s*$)"
# Frontmatter budget for the edge scan. Frontmatter precedes the body, so this
# bounds the read without dropping a realistic `relations:` block; the body is
# never scanned, which keeps a `superseded_by:` mentioned in prose inert.
_EDGE_SCAN_CHARS = 4000
_DATE_RE_FM = re.compile(r"(?m)^(?:updated|date):\s*['\"]?(\d{4})-(\d{2})-(\d{2})")
_CURRENT_INTENT = {"current", "currently", "now", "today", "still", "latest", "actual"}
_STATUS_FADE = float(os.environ.get("OBSIDIAN_SEARCH_STATUS_FADE") or "0.6")


def _note_age_days(text: str, md: Path) -> float:
    """Days since the note last held true: updated: > date: > file mtime."""
    dates = _DATE_RE_FM.findall(text[:400])
    if dates:
        y, mo, d = max(dates)
        try:
            then = datetime(int(y), int(mo), int(d))
            return max(0.0, (datetime.now() - then).days)
        except ValueError:
            pass
    try:
        return max(0.0, (datetime.now().timestamp() - md.stat().st_mtime) / 86400)
    except OSError:
        return 0.0


def _link_stem(target: str) -> str:
    """Lowercased note stem a wikilink target points at: the last path component
    with only a literal `.md` removed. Titles are not paths, so `PurePosixPath.stem`
    would cut `Pricing v2.1` to `pricing v2` and the link would never match the
    note `Pricing v2.1.md` (the #93 class, fixed in vault_health.py)."""
    name = target.strip().rsplit("/", 1)[-1]
    if name.lower().endswith(".md"):
        name = name[:-3]
    return name.lower()


def _supersession_edges(text: str) -> tuple[set, set]:
    """Read a note's typed supersession claims out of its frontmatter.

    Returns (supersedes, superseded_by), each a set of lowercased note stems a
    wikilink points at. Only frontmatter is read, so a `superseded_by:` word in
    the body is not a claim.

    Both storage shapes are honoured because the vault accepts both: the legacy
    top-level scalars (`supersedes: "[[A]]"`, `superseded_by: "[[B]]"`) and the
    `relations:` block from Rule 6 in references/ai-first-rules.md, as either an
    inline array or a list:

        relations:
          supersedes: ["[[Knowledge/ADR-006]]"]
          superseded_by:
            - "[[ADR-008]]"

    A target counts by its note stem, the same key the rerank already compares
    paths with, so a vault-relative path in the link resolves. A `relations:`
    key outside the two supersession types produces an edge the freshness rerank
    does not act on; the typed-edge lint still validates it."""
    window = text[:_EDGE_SCAN_CHARS]
    fm_lines, _, had_fm = _split_frontmatter(window)
    if not had_fm:
        if not (window.startswith("---") and len(window) == _EDGE_SCAN_CHARS):
            return set(), set()
        # The frontmatter is longer than the window, so its closing fence is not
        # in view. Read the lines that are, without the last one, which may be cut.
        fm_lines = window.splitlines()[1:-1]

    def targets(raw: str) -> set:
        return {_link_stem(t) for t in _WIKILINK_TARGET_RE.findall(raw) if t.strip()}

    supersedes: set = set()
    superseded_by: set = set()
    sinks = {"supersedes": supersedes, "superseded_by": superseded_by}
    key: Optional[str] = None          # the relation type currently collecting
    for line in fm_lines:
        if not line.strip():
            continue
        # YAML allows the items of a list at column 0, under their key.
        item_at_col_0 = line.startswith("-") and key in sinks
        if line[:1] not in (" ", "\t") and not item_at_col_0:
            # A column-0 key ends any open block and may open a new one.
            m = _EDGE_KEY_RE.match(line)
            key = None
            if not m:
                continue
            name, raw = m.group(1), m.group(2)
            if name in sinks:
                # Scalar or inline array; a bare key starts a list block whose
                # items the indented branch below collects.
                sinks[name] |= targets(raw)
                key = None if raw.strip() else name
            elif name == "relations" and raw.strip():
                # Inline mapping: relations: {supersedes: ["[[A]]"], ...}
                # The array ends at the `]` before a `,` or `}`, not at the
                # first `]`, which would close the first wikilink and drop
                # every target after it.
                for subs in re.findall(_INLINE_EDGE_RE.format(key="supersedes"), raw):
                    supersedes |= targets(subs)
                for subs in re.findall(_INLINE_EDGE_RE.format(key="superseded_by"), raw):
                    superseded_by |= targets(subs)
            continue
        body = line.strip()
        if body.startswith("-"):
            if key in sinks:
                sinks[key] |= targets(body)
            continue
        m = _EDGE_KEY_RE.match(body)
        if not m:
            continue
        key = m.group(1)               # a relation type inside `relations:`
        if key in sinks:
            sinks[key] |= targets(m.group(2))
    return supersedes, superseded_by


def _freshness_rerank(results, vault: Path, current_intent: bool):
    """Post-fusion re-rank: the semantic arm knows nothing about time or status,
    so fusion happily served a superseded note above the one that still holds for
    a "what is current now" query. Reads only the top results' frontmatter heads
    (cheap): stale-status notes step back always (their own metadata says they
    no longer hold); recency reorders only when the query asks about the
    present. Rank-derived base scores keep this a reorder, never a rewrite.

    Supersession is read from both ends (#408): the note that replaces another
    fades its target even when the target's own status was never updated, and a
    note whose own frontmatter says `relations.superseded_by` steps back for the
    same reason a stale `status:` does."""
    # Pass 1: read the frontmatter window once per candidate; collect every note
    # some OTHER candidate claims to supersede (by wikilink target stem,
    # lowercased), and every note that says another note replaced it.
    heads: list[str] = []
    superseded_targets: set = set()
    self_superseded: set = set()
    for r in results:
        try:
            text = (vault / r["path"]).read_text(
                encoding="utf-8-sig", errors="ignore")[:_EDGE_SCAN_CHARS]
        except OSError:
            text = ""
        head = text[:400]
        heads.append(head)
        if not text:
            continue
        supersedes, superseded_by = _supersession_edges(text)
        superseded_targets |= supersedes
        if superseded_by:
            self_superseded.add(r["path"])

    rescored = []
    for i, (r, head) in enumerate(zip(results, heads, strict=True)):
        weight = 1.0
        sm = _STATUS_RE.search(head)
        if sm and sm.group(1).lower() in _STALE_STATUSES:
            weight *= _STATUS_FADE
        stem = PurePosixPath(r["path"]).stem.lower()
        # Reverse edge: a candidate that another candidate supersedes steps
        # back even when its own status was never updated.
        if superseded_targets and stem in superseded_targets:
            weight *= _STATUS_FADE
        # Own edge: `relations.superseded_by` is the note saying it no longer
        # holds - the same admission `status: superseded` makes.
        if r["path"] in self_superseded:
            weight *= _STATUS_FADE
        if current_intent and head:
            weight *= _freshness_weight(_note_age_days(head, vault / r["path"]), True)
        rescored.append((weight / (_RRF_K + i), r))
    rescored.sort(key=lambda t: t[0], reverse=True)
    return [r for _, r in rescored]


def _freshness_weight(age_days: float, current_intent: bool) -> float:
    """Multiplicative band on lexical scores. Default band [0.92, 1.0] only
    breaks near-ties (evergreen notes unharmed); current-intent queries widen
    it to [0.6, 1.0] with a ~90-day half-life - the question said "now"."""
    if current_intent:
        return 0.6 + 0.4 * math.exp(-age_days / 130.0)
    return 0.92 + 0.08 * math.exp(-age_days / 270.0)
_TYPE_RE = re.compile(r"(?m)^type:\s*[\"\']?([A-Za-z0-9_-]+)")


def _type_weight(rel: str, text: str) -> float:
    """Volume knob for a note based on its declared type (folder as fallback)."""
    m = _TYPE_RE.search(text[:400])
    ntype = m.group(1).lower() if m else ""
    if ntype in _ENTITY_TYPES:
        return _SEARCH_ENTITY_BOOST
    if ntype in _LOG_TYPES:
        return _SEARCH_LOG_WEIGHT
    if not ntype and any(part.lower() in _LOG_FOLDERS for part in rel.split("/")[:-1]):
        return _SEARCH_LOG_WEIGHT
    return 1.0

# BM25-style sublinear-TF + length normalization. Env-toggle for A/B (0 = old raw counts).
_SEARCH_LENGTH_NORM = os.environ.get("OBSIDIAN_SEARCH_LENGTHNORM", "1") != "0"

# Optional semantic (meaning-based) layer. Activates ONLY when a local embedding
# index exists at the vault root AND a local Ollama model is reachable - so it is
# opt-in by setup (build the index with scripts/eval/semantic_search.py --build).
# When present, query results are the Reciprocal-Rank-Fusion of lexical + semantic
# (measured best all-rounder). Any failure (no index, Ollama down, bad response)
# silently falls back to pure lexical, so search never breaks or hangs.
_SEMANTIC_INDEX_FILE = ".obsidian-semantic-index.json"
_OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434").rstrip("/")
_EMBED_MODEL = os.environ.get("OBSIDIAN_EMBED_MODEL", "bge-m3")
# Backend mirrors scripts/eval/semantic_search.py: "ollama" (default, local) or
# "openai" (any OpenAI-compatible /v1/embeddings - other local runtimes or a cloud API).
_EMBED_BACKEND = os.environ.get("OBSIDIAN_EMBED_BACKEND", "ollama").lower()
_EMBED_URL = os.environ.get("OBSIDIAN_EMBED_URL", _OLLAMA_URL).rstrip("/")
_EMBED_KEY = os.environ.get("OBSIDIAN_EMBED_KEY", "")
_SEMANTIC_ENABLED = os.environ.get("OBSIDIAN_SEARCH_SEMANTIC", "1") != "0"
_SEMANTIC_FALLBACK_WARNED = False
_SEMANTIC_FALLBACK_LOCK = Lock()
_RRF_K = 60
_FUSE_DEPTH = 25  # how many from each ranking feed the fusion
# Semantic votes count more than lexical ones in the fusion. Measured on the
# straightened ruler (fix 11/24): flat 1:1 fusion let noisy term-dense log
# notes demote answers pure semantic had ranked #1 (paraphrase recall@1
# 8% fused vs 50% semantic on the audit cases). Re-tuned per model on the
# measured sweep (w=3 for mxbai; w=5/10/20 each strictly better on bge-m3):
# at 20 the lexical arm is a tiebreak plus coverage for notes written since
# the last index build, and the default converges to pure-semantic quality.
_RRF_SEMANTIC_WEIGHT = float(os.environ.get("OBSIDIAN_RRF_SEMANTIC_WEIGHT") or "20.0")
# Lexical rank carries signal only near the top: on paraphrase queries the
# tail of the lexical ranking is term-frequency noise, and letting 25 noisy
# entries vote demoted semantic answers.
#
# The default does NOT cap it (#262). This is the lever for that failure, and it
# ships at _FUSE_DEPTH, so `min(_FUSE_DEPTH, _FUSE_LEX_DEPTH)` in _semantic_fuse
# is the full depth until someone sets the variable - the sweep that chose
# _RRF_SEMANTIC_WEIGHT never picked a value here. Lowering it (5-10) is the
# documented way out when a lexical tail displaces an exact match; it is not the
# default because no measured sweep has backed one, and the weight already
# converges the fusion to pure-semantic quality on the case sets that were run.
_FUSE_LEX_DEPTH = int(os.environ.get("OBSIDIAN_RRF_LEX_DEPTH") or "25")
# How long one query embedding may take before search falls back to lexical.
# The index build waits 120s with retries; a query waits this long with none,
# so on a loaded machine or a cold model load an index that built fine can
# still fail to fuse (#386). Raise it there rather than lose the semantic arm.
# A value that is not a positive number keeps the default and says so, because
# this is read at import: raising here would take the whole search down.
def _query_timeout_from_env(default: float = 10.0) -> float:
    raw = os.environ.get("OBSIDIAN_EMBED_QUERY_TIMEOUT")
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        value = 0.0
    if 0.0 < value < float("inf"):
        return value
    print(
        f"warning: OBSIDIAN_EMBED_QUERY_TIMEOUT={raw!r} is not a positive number "
        f"of seconds; using {default:g}",
        file=sys.stderr,
    )
    return default


_EMBED_QUERY_TIMEOUT = _query_timeout_from_env()
# The semantic index is built on demand and never invalidates itself, so a note
# written after the last build is invisible to the semantic arm. On English
# queries the lexical arm covers for that; on a query in another language it
# contributes nothing (measured: on the RU/ES case set every hit came from the
# semantic arm, lexical rank was absent or in the hundreds), so an unindexed
# note is simply unfindable. Found at 29% uncovered on a real vault, silently.
# Warned, never auto-rebuilt: rebuilding mid-search would stall the query for
# minutes, and the user may not want an embedding pass running unprompted.
_INDEX_STALE_WARN_PCT = float(os.environ.get("OBSIDIAN_INDEX_STALE_WARN_PCT") or "5.0")
_STALE_WARNED_FOR: Optional[str] = None

# Bounds keep search fast and reads safe. The scan cap exists to stop a runaway
# walk on pathological trees, NOT to slice a real vault: 10k covers personal
# vaults several times over, it is env-tunable, notes iterate newest-first so a
# bite drops the oldest notes (never an arbitrary filesystem-order slice), and
# search warns when it truncates (stress-test fix 12/24 - the old silent 2000
# cap made ~342 of the maintainer's 2342 notes randomly unsearchable).
_MAX_FILES_SCANNED = int(os.environ.get("OBSIDIAN_SEARCH_MAX_FILES") or "10000")
_MAX_FILE_BYTES = 200_000
_SNIPPET_CHARS = 320
_READ_CAP = 20_000

# Platform-neutral preamble name. Legacy notes remain valid: a vault is durable
# memory, so changing the preferred label must not make years of Claude-authored
# notes fail validation when Codex, Gemini, Hermes, or another agent reads them.
_PREAMBLE_HEADING = "For future agent"
# Two accepted spellings (ai-first-rules.md rule 2): the heading every command
# writes, and the Obsidian callout form `> [!info]- For future agent` (any
# callout type, folded or not) a vault may prefer so a human sees the note
# content first (#237). The write-time hook and vault_health match the same two.
_PREAMBLE_RE = re.compile(
    r"(?mi)^(?:##[ \t]+|>[ \t]*\[![A-Za-z][\w-]*\][-+]?[ \t]+)"
    r"For future (?:agent|AI|Claude|Codex)[ \t]*$"
)
_VALIDATION_EXEMPT_ROOT_FILES = {
    "_CLAUDE.md", "AGENTS.md", "Home.md", "index.md", "log.md",
    "catchup.md", "INSTALL.md",
}


# Where the config lives, and what it says, is scripts/osb_env.py's question.
# This module used to answer it itself (#160, same root cause as #124) with a
# second hand-rolled parser, which is how the toolkit ended up with six of them.
# osb_env is deliberately stdlib-only for exactly this caller: the MCP server
# runs under `uv run --no-project --with 'mcp>=2.3,<3'`, with no python-dotenv
# installed, so it cannot use the research toolkit's loader.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import osb_env  # noqa: E402  (depends on the sys.path insert above)
from vault_folders import root_folder  # noqa: E402


def resolve_vault() -> Path:
    """Return the configured vault dir, or raise with a clear message.

    Reads OBSIDIAN_VAULT_PATH from the environment first, then falls back to
    ~/.config/obsidian-second-brain/.env - the location architecture.md documents.
    Before #160 only the environment was checked, so plugin-marketplace installs
    that configured the vault in .env got a non-functional MCP server."""
    raw = osb_env.env_value(_VAULT_ENV)
    if not raw:
        raise RuntimeError(
            f"{_VAULT_ENV} is not set (checked the environment and {osb_env.env_file()})"
        )
    vault = Path(raw).expanduser().resolve()
    if not vault.is_dir():
        raise RuntimeError(f"vault path does not exist: {vault}")
    return vault


def _cosine(a: List[float], b: List[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    # strict=True: a and b are already verified equal-length above, so this
    # never raises. It documents that invariant instead of letting a future
    # edit that removes the length check silently reintroduce a truncated,
    # wrong-but-plausible-looking dot product (see #164).
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def _unit(v: List[float]) -> Optional[List[float]]:
    """Return v scaled to length 1, or None when it has no length."""
    n = math.sqrt(sum(x * x for x in v))
    if not n:
        return None
    return [x / n for x in v]


def _dot(a: List[float], b: List[float]) -> float:
    """Cosine for two already-normalized vectors: just the dot product.

    _cosine recomputed BOTH norms on every call. Profiled on a ~2,900-note vault
    it was called 6,455 times for a single query and recomputed the query's own
    norm - invariant across the entire loop - every one of those times. Chunk
    norms were also recomputed per query although they only change when the
    index is rebuilt. Normalizing the query once and caching normalized chunk
    vectors alongside the loaded index removes both.
    """
    if len(a) != len(b):
        return 0.0
    # strict=True: see _cosine above - this is defence in depth, not a live
    # bug fix, since the length check just above already guarantees a and b
    # match. It's called in a tight loop over every chunk in the vault, so
    # keep it a documented invariant rather than a silent truncation risk.
    return sum(x * y for x, y in zip(a, b, strict=True))


def _embed_query(text: str, model: Optional[str] = None) -> Optional[List[float]]:
    """One fast embedding call for the query via the configured backend. Short
    timeout, no retries - search must stay snappy; on any failure the caller falls
    back to lexical. Supports Ollama (default) and OpenAI-compatible endpoints.
    model: pass the INDEX's model so query and note vectors share one space."""
    model = model or _EMBED_MODEL
    if _EMBED_BACKEND == "openai":
        headers = {"Content-Type": "application/json"}
        if _EMBED_KEY:
            headers["Authorization"] = f"Bearer {_EMBED_KEY}"
        body = json.dumps({"model": model, "input": text[:1200]}).encode()
        url = f"{_EMBED_URL}/v1/embeddings"
    else:
        body = json.dumps({"model": model, "prompt": text[:1200], "keep_alive": "15m"}).encode()
        url = f"{_EMBED_URL}/api/embeddings"
    req = urllib.request.Request(url, data=body, headers=headers if _EMBED_BACKEND == "openai"
                                else {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=_EMBED_QUERY_TIMEOUT) as r:
        data = json.loads(r.read())
    if data.get("embedding"):
        return data["embedding"]
    items = data.get("data")
    if items and isinstance(items, list) and items[0].get("embedding"):
        return items[0]["embedding"]
    return None


# The MCP server is long-running and the per-chunk index is tens of MB: parsing
# it on every search call would dominate latency. Cache by (path, mtime, size)
# so an index rebuild is picked up on the next call (stress-test fix 13/24).
_INDEX_CACHE: Dict[str, Any] = {}

# ── Lexical scan cache ──────────────────────────────────────────────────────
# Every search re-read, re-decoded and re-lowercased every note, then recomputed
# the per-note values that do not depend on the query at all: length norm, type
# weight, stale-status fade and age. Measured on a ~2,900-note vault, a lexical
# search is 0.62s of which roughly 0.2s is file I/O - so this is a useful win
# rather than a transformational one, and worth saying plainly. It matters most
# where searches run back to back: the eval harness does one per case, and
# /obsidian-find is interactive.
#
# Deliberately NOT an inverted term index. Body scoring uses `low.count(term)`,
# which is substring matching - "run" matches "running" - while title scoring
# uses word-start matching with up to 3 trailing word chars (`_count_title_term`)
# to prevent mid-word title hijacks while keeping plurals (issue #519).
#
# Keyed on (mtime_ns, size) so an edited note is re-read on the next search.
# Bounded by total cached characters, evicting oldest-first, so a very large
# vault degrades to the previous behaviour instead of growing without limit.
_SCAN_CACHE: "OrderedDict[str, Any]" = OrderedDict()
_SCAN_CACHE_MAX_CHARS = int(os.environ.get("OBSIDIAN_SCAN_CACHE_CHARS") or "40000000")
_scan_cache_chars = 0


def _scan_entry(md: Path, vault: Path):
    """Per-note scan inputs, cached until the file changes.

    Returns (lowercased_text, title_low, length_norm, static_weight) or None when
    the file is unreadable. `static_weight` folds together every query-independent
    multiplier: de-weight prefix, type weight and stale-status fade.
    """
    global _scan_cache_chars
    key = str(md)
    try:
        st = md.stat()
        stamp = (st.st_mtime_ns, st.st_size)
    except OSError:
        return None

    hit = _SCAN_CACHE.get(key)
    if hit is not None and hit[0] == stamp:
        _SCAN_CACHE.move_to_end(key)
        return hit[1]

    text = _read_safe(md, limit=_MAX_FILE_BYTES)
    if not text:
        return None
    low = text.lower()
    rel = md.relative_to(vault).as_posix()
    weight = 1.0
    if rel in _SEARCH_DEWEIGHT_FILES or rel.startswith(_SEARCH_DEWEIGHT_PREFIXES):
        weight *= _SEARCH_DEWEIGHT_FACTOR
    else:
        weight *= _type_weight(rel, text)
    sm = _STATUS_RE.search(text[:400])
    if sm and sm.group(1).lower() in _STALE_STATUSES:
        weight *= _STATUS_FADE
    entry = (low, md.stem.lower(), 1.0 + math.log1p(len(low) / 1000.0), weight,
             _note_age_days(text, md), text)

    if hit is not None:
        _scan_cache_chars -= len(hit[1][0])
    _SCAN_CACHE[key] = (stamp, entry)
    _SCAN_CACHE.move_to_end(key)
    _scan_cache_chars += len(low)
    while _scan_cache_chars > _SCAN_CACHE_MAX_CHARS and len(_SCAN_CACHE) > 1:
        _, old = _SCAN_CACHE.popitem(last=False)
        _scan_cache_chars -= len(old[1][0])
    return entry


def _load_index_cached(index_path: Path) -> dict:
    st = index_path.stat()
    key = (str(index_path), st.st_mtime_ns, st.st_size)
    if _INDEX_CACHE.get("key") != key:
        _INDEX_CACHE["key"] = key
        index = json.loads(index_path.read_text(encoding="utf-8"))
        # Pre-normalize every chunk vector once per index load instead of once
        # per query. Stored under a private key so a rebuilt index cannot serve
        # stale norms - the cache key already covers mtime and size.
        for n in (index.get("notes") or {}).values():
            vecs = n.get("vecs") or ([n["vec"]] if n.get("vec") else [])
            n["_unit"] = [u for u in (_unit(v) for v in vecs) if u]
        _INDEX_CACHE["index"] = index
    return _INDEX_CACHE["index"]


def index_coverage(vault: Path) -> Dict[str, Any]:
    """How much of the vault the semantic index actually covers.

    Shared by search (which warns) and vault_health (which reports), so the two
    can never disagree about whether an index is current.
    """
    index_path = vault / _SEMANTIC_INDEX_FILE
    if not index_path.exists():
        return {"index": False, "scanned": 0, "indexed": 0, "missing": 0, "pct_missing": 0.0}
    try:
        notes = (_load_index_cached(index_path).get("notes") or {})
    except Exception:
        return {"index": False, "scanned": 0, "indexed": 0, "missing": 0, "pct_missing": 0.0}
    scanned = {md.relative_to(vault).as_posix() for md in _iter_notes(vault)}
    missing = len(scanned - set(notes))
    return {
        "index": True,
        "scanned": len(scanned),
        "indexed": len(notes),
        "missing": missing,
        "pct_missing": (100.0 * missing / len(scanned)) if scanned else 0.0,
    }


def _warn_if_index_stale(vault: Path, scanned: List[str], notes: Dict[str, Any]) -> None:
    """Warn once per index version, using the paths search already walked.

    Reuses the search loop's own scan rather than re-walking the vault, so the
    check costs a set difference and cannot slow a query down.
    """
    global _STALE_WARNED_FOR
    key = str(_INDEX_CACHE.get("key"))
    if _STALE_WARNED_FOR == key or not scanned:
        return
    _STALE_WARNED_FOR = key
    missing = len(set(scanned) - set(notes))
    pct = 100.0 * missing / len(scanned)
    if pct < _INDEX_STALE_WARN_PCT:
        return
    print(
        f"warning: the semantic index covers {len(notes)} of {len(scanned)} notes; "
        f"{missing} ({pct:.0f}%) are missing and will not be found by meaning, only "
        f"by literal word match. Rebuild: uv run python scripts/eval/semantic_search.py "
        f"--path \"<vault>\" --build (incremental - only new and changed notes re-embed).",
        file=sys.stderr,
    )


def _semantic_fuse(
    query: str, lexical: List[Dict[str, Any]], vault: Path, limit: int,
    enabled: Optional[bool] = None, scanned: Optional[List[str]] = None,
    on_fallback: Optional[Callable[[str], None]] = None,
    keep_scores: bool = False,
) -> Optional[List[Dict[str, Any]]]:
    """Fuse lexical results with local semantic ranking via RRF. Returns None (so the
    caller uses pure lexical) whenever semantic is unavailable or anything fails.
    enabled overrides the env toggle for this call (None = follow the env).
    keep_scores leaves the fused "score" on each result and adds "semantic_score",
    the note's best-chunk cosine (None when the note is outside the semantic top)."""
    active = _SEMANTIC_ENABLED if enabled is None else enabled
    if not active:
        if enabled is None:
            _report_semantic_fallback("disabled by configuration", on_fallback, warn=False)
        return None
    index_path = vault / _SEMANTIC_INDEX_FILE
    if not index_path.exists():
        _report_semantic_fallback("semantic index missing", on_fallback, warn=False)
        return None
    try:
        index = _load_index_cached(index_path)
        notes = index.get("notes") or {}
        if not notes:
            _report_semantic_fallback("semantic index has no vectors", on_fallback)
            return None
        _warn_if_index_stale(vault, scanned or [], notes)
        # The query MUST be embedded with the model the index was built with -
        # vectors from different models live in different spaces (fix 16/24).
        try:
            qvec = _embed_query(query, model=index.get("model") or _EMBED_MODEL)
        except Exception as exc:
            reason = getattr(exc, "reason", None)
            timed_out = isinstance(exc, TimeoutError) or isinstance(reason, TimeoutError) \
                or "timed out" in str(exc).lower()
            _report_semantic_fallback(
                "embedding timed out" if timed_out else f"semantic error ({type(exc).__name__})",
                on_fallback,
                warn=True,
            )
            return None
        if not qvec:
            _report_semantic_fallback("query embedding unavailable", on_fallback, warn=True)
            return None
        # Normalize the query ONCE. It is invariant across the whole scoring
        # loop, and recomputing its norm per comparison was a third of the work.
        qunit = _unit(qvec)
        if not qunit:
            _report_semantic_fallback("query embedding is invalid", on_fallback, warn=True)
            return None
        # Best-chunk scoring (fix 13/24): a note is as relevant as its most
        # relevant section, not the average of everything it contains.
        def _note_score(rel, n):
            """A note is as relevant as its most relevant section. Pure max won
            the measured sweep (vs multiplicative type weights on cosine - which
            deleted log notes outright, recall halved - vs additive nudges, vs a
            70/30 max+mean blend): fix 13/24, all variants scored on both case
            sets before shipping."""
            units = n.get("_unit") or []
            return max((_dot(qunit, v) for v in units), default=0.0)

        sem = sorted(
            ({"path": rel, "title": n.get("title", rel), "score": _note_score(rel, n)}
             for rel, n in notes.items() if n.get("_unit")),
            key=lambda r: r["score"], reverse=True,
        )[:_FUSE_DEPTH]
        if not sem:
            _report_semantic_fallback("semantic index has no usable vectors", on_fallback)
            return None
        lex_rank = {r["path"]: i for i, r in enumerate(lexical[:min(_FUSE_DEPTH, _FUSE_LEX_DEPTH)])}
        sem_rank = {r["path"]: i for i, r in enumerate(sem)}
        snippet = {r["path"]: r.get("snippet", "") for r in lexical}
        title = {r["path"]: r["title"] for r in lexical}
        for r in sem:
            title.setdefault(r["path"], r["title"])
        fused = []
        for p in set(lex_rank) | set(sem_rank):
            s = (1.0 / (_RRF_K + lex_rank[p]) if p in lex_rank else 0.0) \
                + (_RRF_SEMANTIC_WEIGHT / (_RRF_K + sem_rank[p]) if p in sem_rank else 0.0)
            fused.append({"path": p, "title": title.get(p, p), "snippet": snippet.get(p, ""), "score": s})
        fused.sort(key=lambda r: r["score"], reverse=True)
        out = fused[:limit]
        if keep_scores:
            cosine = {r["path"]: r["score"] for r in sem}
            for r in out:
                r["score_kind"] = "fused"
                r["semantic_score"] = cosine.get(r["path"])
        else:
            for r in out:
                r.pop("score", None)
        return out
    except Exception as exc:
        reason = getattr(exc, "reason", None)
        timed_out = isinstance(exc, TimeoutError) or isinstance(reason, TimeoutError) \
            or "timed out" in str(exc).lower()
        _report_semantic_fallback(
            "embedding timed out" if timed_out else f"semantic error ({type(exc).__name__})",
            on_fallback,
            warn=False,
        )
        return None  # any failure -> pure lexical, never break search


def _report_semantic_fallback(
    reason: str, callback: Optional[Callable[[str], None]], *, warn: bool = False
) -> None:
    """Report degraded search once per process and expose per-query eval telemetry."""
    global _SEMANTIC_FALLBACK_WARNED
    if callback is not None:
        callback(reason)
    if not warn:
        return
    with _SEMANTIC_FALLBACK_LOCK:
        should_warn = not _SEMANTIC_FALLBACK_WARNED
        _SEMANTIC_FALLBACK_WARNED = True
    if should_warn:
        print(
            f"warning: semantic search fell back to lexical results ({reason})",
            file=sys.stderr,
        )


def search(
    query: str, *, limit: int = 6, semantic: Optional[bool] = None,
    on_semantic_fallback: Optional[Callable[[str], None]] = None,
    with_scores: bool = False,
) -> List[Dict[str, Any]]:
    """Bounded keyword search over vault markdown, fused with local semantic search
    when an embedding index + Ollama are available (else pure lexical).

    semantic: force fusion on/off for this call. None (the default, what the MCP
    serves) follows OBSIDIAN_SEARCH_SEMANTIC. The eval harness passes False to get
    a genuinely pure lexical ranking - before this switch existed, "--mode lexical"
    silently measured the fused blend under a false label (stress-test fix 10/24).

    with_scores: keep each result's "score" and tag it with "score_kind":
    "lexical" (raw term score) or "fused" (RRF score, plus "semantic_score", the
    note's best-chunk cosine). Off by default, so the MCP output is unchanged.
    The eval harness turns it on to judge no-answer cases against a threshold.
    Ranking is identical either way."""
    vault = resolve_vault()
    terms = _query_terms(query)
    if not terms:
        # Query was all stopwords/short tokens - fall back to the raw terms so a
        # search like "the who" still returns something rather than nothing. (CJK
        # is already fully captured above, so this only relaxes the English side.)
        terms = _query_terms(query, drop_stopwords=False)
    if not terms:
        return []
    current_intent = bool(_CURRENT_INTENT & {t.lower() for t in re.split(r"\W+", query)})
    # Query-aware dispatch (fix 11/24): a single exact token ("OKF", "docker") is
    # a lookup, not a question - bare tokens embed near-meaninglessly, and fusing
    # semantic noise into an exact hit demoted it (OKF: lexical rank 2 -> fused
    # rank 5 in the audit). Multi-word queries keep the semantic-weighted fusion.
    if semantic is None and len(terms) == 1:
        semantic = False
    limit = max(1, min(int(limit), 20))
    title_matchers = [(t, _title_term_pattern(t)) for t in terms]
    scored: List[Dict[str, Any]] = []
    # Every note the scan reached, scoring or not. The staleness check diffs
    # this against the index for free rather than walking the vault a second time.
    seen: List[str] = []
    truncated = False
    for i, md in enumerate(_iter_notes(vault)):
        if i >= _MAX_FILES_SCANNED:
            truncated = True
            break
        seen.append(md.relative_to(vault).as_posix())
        entry = _scan_entry(md, vault)
        if entry is None:
            continue
        low, title_low, length_norm, static_weight, age_days, text = entry
        # Sublinear term frequency + length normalization (BM25-style): a note that
        # repeats a term 50 times in passing should not outrank a short note that has
        # the term in its title. log1p saturates repeated mentions; dividing the body
        # contribution by a length factor stops long notes winning on sheer volume.
        # Title matches stay a strong, length-independent signal.
        if _SEARCH_LENGTH_NORM:
            title_score = 0.0
            body_score = 0.0
            for t, pat in title_matchers:
                tc = _count_title_term(title_low, t, pat)
                if tc:
                    title_score += 5.0 * (1.0 + math.log1p(tc))
                bc = low.count(t)
                if bc:
                    body_score += 1.0 + math.log1p(bc)
            score = title_score + (body_score / length_norm)
        else:
            score = float(
                sum(
                    low.count(t) + 5 * _count_title_term(title_low, t, pat)
                    for t, pat in title_matchers
                )
            )
        if score:
            rel = md.relative_to(vault).as_posix()
            # static_weight folds the de-weight prefix, type weight and stale
            # status; all three are query-independent and cached with the note.
            score *= static_weight
            score *= _freshness_weight(age_days, current_intent)
            scored.append(
                {
                    "path": rel,
                    "title": md.stem,
                    "score": score,
                    "snippet": _snippet(text, terms),
                }
            )
    if truncated:
        print(
            f"warning: search scanned only the newest {_MAX_FILES_SCANNED} notes; "
            f"raise OBSIDIAN_SEARCH_MAX_FILES to cover the whole vault",
            file=sys.stderr,
        )
    scored.sort(key=lambda r: r["score"], reverse=True)
    if on_semantic_fallback is None:
        fused = _semantic_fuse(
            query, scored, vault, limit, enabled=semantic, scanned=seen,
            keep_scores=with_scores,
        )
    else:
        fused = _semantic_fuse(
            query, scored, vault, limit, enabled=semantic, scanned=seen,
            on_fallback=on_semantic_fallback, keep_scores=with_scores,
        )
    if fused is not None:
        return _freshness_rerank(fused, vault, current_intent)
    if with_scores:
        for r in scored[:limit]:
            r["score_kind"] = "lexical"
    else:
        for r in scored:
            r.pop("score", None)
    # The pure-lexical fallback gets the same freshness/supersession rerank -
    # it used to skip it entirely, so keyless installs never got the status
    # fade the comment above promises for the lexical arm.
    return _freshness_rerank(scored[:limit], vault, current_intent)


def read_note(
    rel: str,
    *,
    offset: int = 0,
    limit: int = _READ_CAP,
) -> Dict[str, Any]:
    """Read a paginated note by vault-relative path.

    The old connector silently sliced every note at 20k characters while the
    MCP tool promised "full content". Large project dossiers therefore hid the
    newest sections from non-filesystem clients. Keep a bounded default, but
    return explicit pagination metadata so callers can read to EOF.
    """
    vault = resolve_vault()
    rel = (rel or "").strip()
    if not rel:
        return {"error": "path is required"}
    if not isinstance(offset, int) or offset < 0:
        return {"error": "offset must be a non-negative integer"}
    if not isinstance(limit, int) or limit < 1 or limit > _READ_CAP:
        return {"error": f"limit must be between 1 and {_READ_CAP}"}
    target = _resolve_in_vault(vault, rel)
    if target is None:
        return {"error": "path is outside the vault"}
    text = _read_safe(target)
    if text is None:
        return {"error": f"not found: {rel}"}
    total = len(text)
    content = text[offset:offset + limit]
    end = offset + len(content)
    return {
        "path": rel,
        "content": content,
        "offset": offset,
        "limit": limit,
        "total_chars": total,
        "truncated": end < total,
        "next_offset": end if end < total else None,
    }


def _prepare_note_content(content: str, summary: Optional[str] = None) -> str:
    """Return one non-empty, platform-neutral preamble plus the note body.

    Agents naturally supplied the preamble required by the skill, while the
    MCP server also generated one. That produced two or three empty headings in
    real notes. Accept legacy/model-specific headings, collapse any repeated
    leading copies, and emit the canonical generic label exactly once.
    """
    text = content.strip()
    had_heading = False
    while True:
        match = _PREAMBLE_RE.match(text)
        if not match:
            break
        had_heading = True
        text = text[match.end():].lstrip("\r\n \t")

    if summary is not None:
        preamble = summary.strip()
        rest = text
    elif had_heading:
        # The caller already structured the content: after removing duplicate
        # labels, the first paragraph is the preamble and remains in place.
        preamble = ""
        rest = text
    else:
        # Promote the first prose paragraph into the preamble instead of copying
        # it twice. A summary beginning with another H2 is not a summary.
        blocks = re.split(r"\n[ \t]*\n", text, maxsplit=1)
        preamble = blocks[0].strip()
        rest = blocks[1].strip() if len(blocks) == 2 else ""

    if had_heading and summary is None:
        first = next((line.strip() for line in rest.splitlines() if line.strip()), "")
        if not first or first.startswith("##"):
            raise ValueError("the preamble is empty; add 2-3 summary sentences after the heading")
        return f"## {_PREAMBLE_HEADING}\n{rest}\n"

    if not preamble or preamble.startswith("##"):
        raise ValueError("summary must be a non-empty prose paragraph")
    body = f"## {_PREAMBLE_HEADING}\n{preamble}\n"
    if rest:
        body += f"\n{rest}\n"
    return body


# ---- service-side bookkeeping ---------------------------------------------------
# A write through the MCP server used to end at _write_atomic: the note existed,
# but the vault's own rules - one operation-log line per write, an index entry
# for a new note, a validation pass - were left to the calling agent, which from
# another project may only capture into Inbox/ and cannot touch anything else.
# The service does that bookkeeping now and reports each part separately, so
# "saved" never implies "logged", "indexed", or "validated". Anything beyond the
# vault (a git commit, a sync) stays outside the server: set
# OBSIDIAN_POST_WRITE_CMD to a command that receives <vault> <note> <action>.
_BOOKKEEPING_ENV = "OBSIDIAN_BOOKKEEPING"        # "0" turns the log line, index entry and validation off
_POST_WRITE_ENV = "OBSIDIAN_POST_WRITE_CMD"      # optional command run after every successful write
_POST_WRITE_TIMEOUT_ENV = "OBSIDIAN_POST_WRITE_TIMEOUT"  # seconds, default 45


def _bookkeeping_enabled() -> bool:
    return os.environ.get(_BOOKKEEPING_ENV, "1").strip() != "0"


def _is_bookkeeping_surface(rel: str) -> bool:
    """The operation log and the catalog: a write to them is never logged (no loops)."""
    r = rel.replace("\\", "/").lower()
    return r.startswith("logs/") or r in {"log.md", "index.md"}


def _append_log_line(vault: Path, action: str, description: str) -> str:
    """One operation-log line, in the vault's own convention: a per-day file when
    `Logs/` exists (as /obsidian-init creates it), else a dated section in log.md."""
    now = datetime.now()
    day = now.strftime("%Y-%m-%d")
    logs = vault / root_folder(vault, "Logs")
    if logs.is_dir():
        f = logs / f"{day}.md"
        if not f.exists():
            f.write_text(f"---\ntype: log\ndate: {day}\nai-first: true\n---\n\n# {day}\n\n", encoding="utf-8")
        with f.open("a", encoding="utf-8") as fh:
            fh.write(f"**{now.strftime('%H:%M')}** - {action} | {description}\n")
        return f"{logs.name}/{day}.md"
    with (vault / "log.md").open("a", encoding="utf-8") as fh:
        fh.write(f"\n## [{day}] {action} | {description}\n")
    return "log.md"


_SUMMARY_LIMIT = 140
_LOG_TITLE_LIMIT = 80
# The longest link a cut may keep whole. save_note names a note `Inbox/<date> - `
# plus an 80-character slug, 103 characters with the brackets; a longer span
# between `[[` and `]]` is pasted data such as `data = [[0,1,...,1499]]`.
_WIKILINK_MAX = 120


def _cut_outside_wikilinks(text: str, limit: int) -> str:
    """`text` cut to about `limit` characters, never ending inside a wikilink. A
    plain cut left lines ending in `... following [[2026-09-25 - leane-wor`, which
    renders as literal brackets and makes link scanners pair it with the next
    line's `]]`. A link the cut lands in is kept whole when it closes and is
    link-sized; otherwise the text stops before it. The result is never longer
    than `limit + _WIKILINK_MAX`."""
    opened = text.rfind("[[", 0, limit + 1)
    if opened == -1:
        return text[:limit]
    closes = text.find("]]", opened + 2)
    if closes != -1 and closes + 2 <= limit:
        return text[:limit]
    if closes == -1 or closes + 2 - opened > _WIKILINK_MAX:
        return text[:opened].rstrip()
    return text[: closes + 2]


def _summary_excerpt(content: str, limit: int = _SUMMARY_LIMIT) -> str:
    """The note's first line, whitespace collapsed and cut for its index entry."""
    return _cut_outside_wikilinks(re.sub(r"\s+", " ", content.split("\n", 1)[0]).strip(), limit)


def _add_index_entry(vault: Path, rel: str, summary: str) -> str:
    """Append `- [[note]] - summary` under index.md's section for the note's folder
    (`## Inbox/`, `## wiki/entities/`, ...). Reports rather than guesses when the
    catalog has no such section - index layouts differ per vault."""
    idx = vault / "index.md"
    if not idx.is_file():
        return "index.md not found; no entry added"
    if "/" not in rel:
        return "root note; index.md entries are per folder, none added"
    folder = rel.rsplit("/", 1)[0]
    text = idx.read_text(encoding="utf-8-sig")
    m = re.search(rf"^##\s+{re.escape(folder)}/?\s*$", text, re.M)
    if not m:
        return f"index.md has no '## {folder}/' section; no entry added"
    nxt = re.search(r"^## ", text[m.end():], re.M)
    end = m.end() + (nxt.start() if nxt else len(text) - m.end())
    section = text[m.end():end]
    bullet = f"- [[{rel[:-3]}]] - {summary}\n"
    bullets = list(re.finditer(r"^- \[\[.*$", section, re.M))
    if bullets:
        at = m.end() + bullets[-1].end() + 1
        new = text[:at] + bullet + text[at:]
    else:
        new = text[:end].rstrip("\n") + "\n\n" + bullet + ("\n" if nxt else "") + text[end:]
    _write_atomic(idx, new)
    return f"index.md '## {folder}/' entry added"


def _split_post_write_cmd(cmd: str, windows: bool = os.name == "nt") -> List[str]:
    """Split OBSIDIAN_POST_WRITE_CMD into argv. POSIX shlex off Windows. On
    Windows, POSIX shlex would eat every backslash in a path, and non-POSIX
    shlex keeps the quote marks, so a quoted "C:\\Program Files\\...\\x.exe"
    reached subprocess with its quotes and was never found. Split non-POSIX,
    then drop one layer of matching surrounding quotes per token, the rule
    scripts/eval/retrieval_eval.py uses for the same job."""
    if not windows:
        return shlex.split(cmd)
    parts = []
    for token in shlex.split(cmd, posix=False):
        if len(token) >= 2 and token[0] == token[-1] and token[0] in ("'", '"'):
            token = token[1:-1]
        parts.append(token)
    return parts


def _run_post_write(vault: Path, rel: str, action: str) -> Optional[Dict[str, Any]]:
    """Run OBSIDIAN_POST_WRITE_CMD <vault> <note> <action>, bounded, never raising.
    Absent variable: None (the key is omitted). Otherwise a small report."""
    cmd = os.environ.get(_POST_WRITE_ENV, "").strip()
    if not cmd:
        return None
    try:
        timeout = float(os.environ.get(_POST_WRITE_TIMEOUT_ENV) or "45")
    except ValueError:
        timeout = 45.0
    argv = _split_post_write_cmd(cmd) + [str(vault), rel, action]
    try:
        p = subprocess.run(argv, cwd=str(vault), capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return {"ran": False, "ok": False, "detail": f"command not found: {argv[0]}"}
    except subprocess.TimeoutExpired:
        return {"ran": True, "ok": False, "detail": f"timed out after {timeout:.0f}s"}
    except OSError as exc:
        return {"ran": False, "ok": False, "detail": str(exc)}
    err = (p.stderr or "").strip().splitlines()
    return {"ran": True, "ok": p.returncode == 0, "detail": (err[-1] if err else "ok")[:300]}


def _bookkeep(vault: Path, action: str, rel: str, description: str, *, summary: Optional[str] = None) -> Dict[str, Any]:
    """Validation, index entry (when a summary is given), log line, post-write
    command - each reported under its own key so a caller can see exactly what
    happened after the note was written."""
    out: Dict[str, Any] = {}
    if _bookkeeping_enabled() and not _is_bookkeeping_surface(rel):
        v = validate_note(rel)
        out["validation"] = ({"ok": v.get("ok"), "issues": v.get("issues", [])}
                             if "error" not in v else {"ok": None, "issues": [v["error"]]})
        if summary is not None:
            out["index"] = _add_index_entry(vault, rel, summary)
        out["log"] = _append_log_line(vault, action, description)
    post = _run_post_write(vault, rel, action)
    if post is not None:
        out["post_write"] = post
    return out


_FM_KEY_START_RE = re.compile(r"^([A-Za-z0-9_-]+)[ \t]*:")


def _leading_frontmatter(content: str):
    """(frontmatter_lines, rest) when `content` opens with a `---` block, else (None, content).

    #458: an agent that wants fields save_note has no argument for (`status`,
    `sources`) passes a whole note, frontmatter included. save_note wrote its
    own block in front of it, so the note had two blocks; only the first is
    parsed as frontmatter, which lost the caller's fields. The block is found
    the way validate_note finds it, so both agree on what counts as one.

    Content can also open with a horizontal rule. So a block is merged only
    when every non-blank line in it is YAML-shaped and the first is a key:
    frontmatter is a mapping, so a rule around prose, bullets or an indented
    line stays in the body. A rule around one `Key: value` line still merges;
    without a YAML parser the two cannot be told apart.
    """
    if content.split("\n", 1)[0].rstrip() != "---":
        return None, content
    fm_lines, rest, had = _split_frontmatter(content)
    if not had:
        return None, content
    lines = [line.rstrip("\r") for line in fm_lines]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    inner = [x for x in lines if x.strip()]
    if not (inner and _FM_KEY_START_RE.match(inner[0])
            and all(_YAML_LINE_RE.match(x) for x in inner)):
        return None, content
    return lines, rest.strip()


def save_note(
    title: str,
    content: str,
    *,
    note_type: str = "note",
    tags: Optional[List[str]] = None,
    path: Optional[str] = None,
    summary: Optional[str] = None,
) -> Dict[str, Any]:
    """Write an AI-first note to Inbox or an explicit vault-relative path.

    When `content` opens with its own frontmatter block, that block is merged
    into the note's one block: every line the caller wrote is kept as written,
    and only the keys it lacks (`type`, `date`, `tags`, `ai-first`, `source`)
    are added from the arguments, so a caller's `type:` or `tags:` wins.
    """
    vault = resolve_vault()
    title = (title or "").strip()
    content = (content or "").strip()
    if not title or not content:
        return {"error": "title and content are required"}
    note_type = (note_type or "note").strip() or "note"
    tags = [str(t) for t in (tags or [note_type])]
    caller_fm, content = _leading_frontmatter(content)

    date = datetime.now().strftime("%Y-%m-%d")
    if path:
        requested = path.strip()
        target = _resolve_in_vault(vault, requested)
        if target is None:
            return {"error": "path is outside the vault"}
        if target.suffix.lower() != ".md":
            return {"error": "path must end in .md"}
        if {p.lower() for p in target.relative_to(vault).parts} & _PROTECTED_WRITE_DIRS:
            return {"error": "path is in a protected directory"}
    else:
        inbox = vault / _NOTES_DIR
        target = inbox / f"{date} - {_slug(title)}.md"

    try:
        note_body = _prepare_note_content(content, summary)
    except ValueError as exc:
        return {"error": str(exc)}
    defaults = {
        "type": [f"type: {note_type}"],
        "date": [f"date: {date}"],
        "tags": ["tags:"] + [f"  - {t}" for t in tags],
        "ai-first": ["ai-first: true"],
        "source": ["source: mcp"],
    }
    present = {m.group(1) for line in (caller_fm or []) if (m := _FM_KEY_START_RE.match(line))}
    fm_lines = list(caller_fm or []) + [
        line for key, lines in defaults.items() if key not in present for line in lines
    ]
    frontmatter = "---\n" + "\n".join(fm_lines) + "\n---\n"
    if caller_fm is not None:
        # The index and log lines report the note as written, not the arguments.
        fields = _fm_fields(frontmatter)
        if isinstance(fields.get("type"), str) and fields["type"]:
            note_type = fields["type"]
        if isinstance(fields.get("tags"), list):
            tags = fields["tags"]
    body = f"{frontmatter}\n{note_body}"
    # B7: the filename is date + slug, so a second save with the same title on
    # the same day used to overwrite the first with no error and no backup.
    # Refuse and point at the tool that can actually edit an existing note.
    if target.exists():
        return {
            "error": (
                f"a note already exists at {target.relative_to(vault).as_posix()}; "
                "use obsidian_update_note to append to it, or save under a different title"
            )
        }
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        # Same shapes as move_note (#368): a parent that is an existing file
        # raises FileExistsError, an ancestor that is one NotADirectoryError.
        return {"error": f"could not create the note folder: {exc}"}
    _write_atomic(target, body)
    rel = target.relative_to(vault).as_posix()
    action = "save" if path else "capture"
    first = _summary_excerpt(content)
    tag_note = f" (tags: {', '.join(tags)})" if tags else ""
    result: Dict[str, Any] = {"saved": rel}
    # The title can already end inside a link (capture_idea cuts it at 60). The
    # filename drops the brackets, so only the log line needs the safe cut.
    logged_title = _cut_outside_wikilinks(title, _LOG_TITLE_LIMIT)
    result.update(_bookkeep(vault, action, rel, f"{logged_title} -> [[{rel[:-3]}]]{tag_note}".lstrip(),
                            summary=f"`type: {note_type}`, {action}d {datetime.now().strftime('%Y-%m-%d %H:%M')} through the MCP server. {first}"))
    return result


def capture_idea(text: str, *, tags: Optional[List[str]] = None) -> Dict[str, Any]:
    """Quick idea capture: a lightweight idea note (type: idea) to the Inbox."""
    text = (text or "").strip()
    if not text:
        return {"error": "text is required"}
    title = text.split("\n", 1)[0][:60]
    return save_note(title, text, note_type="idea", tags=tags or ["idea", "capture"])


def update_note(
    rel: str,
    *,
    append: Optional[str] = None,
    heading: Optional[str] = None,
    set_fields: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Guarded edit of an EXISTING vault note.

    Deliberately conservative: it appends a section and/or merges scalar
    frontmatter fields, preserving the rest of the note verbatim. It never
    creates a note (use save_note) or rewrites the body. Block values are
    protected. Replacing an inline list requires another flat inline list.
    Every update stamps `updated: <today>` for provenance.
    """
    vault = resolve_vault()
    rel = (rel or "").strip()
    if not rel:
        return {"error": "path is required"}
    target = _resolve_in_vault(vault, rel)
    if target is None:
        return {"error": "path is outside the vault"}
    if {p.lower() for p in target.relative_to(vault).parts} & _PROTECTED_WRITE_DIRS:
        return {"error": "path is in a protected directory"}
    text = _read_safe(target)
    if text is None:
        return {"error": f"not found: {rel} (update_note only edits existing notes)"}
    if not append and not set_fields:
        return {"error": "nothing to update: provide append and/or set_fields"}

    fm_lines, body, _ = _split_frontmatter(text)
    fields = {str(k): str(v) for k, v in (set_fields or {}).items()}
    # Even an append-only edit replaces this field, so check it with the others.
    fields.setdefault("updated", datetime.now().strftime("%Y-%m-%d"))
    try:
        fm_lines = _apply_fields(fm_lines, fields)
    except ValueError as exc:
        return {"error": str(exc)}

    new_body = body
    if append:
        section = append.strip()
        if heading:
            new_body = new_body.rstrip() + f"\n\n## {heading.strip()}\n\n{section}\n"
        else:
            new_body = new_body.rstrip() + f"\n\n{section}\n"

    out = "---\n" + "\n".join(fm_lines).strip("\n") + "\n---\n\n" + new_body.lstrip("\n")
    if not _unchanged_since(target, text):
        return {"error": f"{rel} {_NOTE_CHANGED_HINT}"}
    _write_atomic(target, out)
    out: Dict[str, Any] = {"updated": rel, "set": sorted(fields.keys()), "appended": bool(append)}
    out.update(_bookkeep(vault, "update", rel, f"[[{rel[:-3]}]] " + ("appended" if append else "fields set: " + ", ".join(sorted(fields.keys())))))
    # Surface a retrieval-affecting change instead of making it silent: a status
    # in _STALE_STATUSES multiplies this note's score in every future search.
    new_status = str(fields.get("status", "")).strip().lower()
    if new_status in _STALE_STATUSES:
        out["faded"] = (
            f"status '{new_status}' de-ranks this note in all future vault search "
            f"(score x{_STATUS_FADE}). Set it only if the note no longer holds."
        )
    return out


def replace_text(rel: str, old_text: str, new_text: str) -> Dict[str, Any]:
    """Replace one exact, unique block in an existing note atomically.

    This is the MCP equivalent of a guarded patch. Requiring an exact unique
    anchor prevents a stale Codex context from rewriting the wrong occurrence,
    while still allowing repairs that append-only update_note cannot express.
    """
    vault = resolve_vault()
    rel = (rel or "").strip()
    if not rel:
        return {"error": "path is required"}
    if not old_text:
        return {"error": "old_text must not be empty"}
    target = _resolve_in_vault(vault, rel)
    if target is None:
        return {"error": "path is outside the vault"}
    if {p.lower() for p in target.relative_to(vault).parts} & _PROTECTED_WRITE_DIRS:
        return {"error": "path is in a protected directory"}
    text = _read_safe(target)
    if text is None:
        return {"error": f"not found: {rel}"}
    count = text.count(old_text)
    if count != 1:
        return {"error": f"old_text must match exactly once; found {count} matches"}
    if not _unchanged_since(target, text):
        return {"error": f"{rel} {_NOTE_CHANGED_HINT}"}
    _write_atomic(target, text.replace(old_text, new_text, 1))
    result: Dict[str, Any] = {"updated": rel, "replacements": 1}
    result.update(_bookkeep(vault, "edit", rel, f"[[{rel[:-3]}]] text replaced"))
    return result


def move_note(source: str, destination: str) -> Dict[str, Any]:
    """Move one note inside the vault without overwriting anything."""
    vault = resolve_vault()
    src = _resolve_in_vault(vault, (source or "").strip())
    dst = _resolve_in_vault(vault, (destination or "").strip())
    if src is None or dst is None:
        return {"error": "source and destination must stay inside the vault"}
    if src.suffix.lower() != ".md" or dst.suffix.lower() != ".md":
        return {"error": "source and destination must be markdown notes"}
    for target in (src, dst):
        if {p.lower() for p in target.relative_to(vault).parts} & _PROTECTED_WRITE_DIRS:
            return {"error": "source or destination is in a protected directory"}
    if not src.is_file():
        return {"error": f"not found: {source}"}
    if dst.exists():
        return {"error": f"destination already exists: {destination}"}
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        # A parent that is an existing file raises FileExistsError, an ancestor
        # that is one raises NotADirectoryError; neither may escape the tool.
        return {"error": f"could not create the destination folder: {exc}"}
    # A preflight exists() check followed by os.replace() has a race: another
    # writer can create the destination between them and be overwritten. So the
    # destination is created with O_CREAT | O_EXCL, which fails if it exists in
    # the same syscall. It is a new file, never a hard link to the source: cloud
    # sync clients (OneDrive, Dropbox, iCloud) track files by identity, and on
    # OneDrive a brief shared inode left two notes with swapped contents (#324). The
    # source is removed only after the copy reads back byte for byte and the
    # source still holds what was copied; on any failure the half-made
    # destination is removed only if it is still the file this call created.
    try:
        data = src.read_bytes()
    except OSError as exc:
        return {"error": f"could not read source: {exc}"}
    try:
        fd = os.open(str(dst), os.O_CREAT | os.O_EXCL | os.O_RDWR | getattr(os, "O_BINARY", 0))
    except FileExistsError:
        return {"error": f"destination already exists: {destination}"}
    except OSError as exc:
        return {"error": f"could not create destination safely: {exc}"}
    # Raw descriptor calls, not a buffered file object: a buffered close after a
    # failed write flushes again and raises past the error return.
    open_fd = [fd]

    def close_fd():
        if open_fd:
            try:
                os.close(open_fd.pop())
            except OSError:
                pass

    try:
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            if not written:
                raise OSError("destination accepted no bytes")
            view = view[written:]
        os.fsync(fd)
        os.lseek(fd, 0, os.SEEK_SET)
        chunks = []
        while True:
            chunk = os.read(fd, 1 << 20)
            if not chunk:
                break
            chunks.append(chunk)
        if b"".join(chunks) != data:
            raise OSError("destination did not read back identical to the source")
        if src.read_bytes() != data:
            raise OSError("source changed during the move; it was left in place")
    except OSError as exc:
        # While our descriptor is open its inode cannot be freed, so no other
        # file can reuse the number (ext4 reuses it at once). Windows cannot
        # unlink a file it holds open, but there no other writer can replace it
        # meanwhile either, so close first and compare. An inode of 0 (some
        # network shares) identifies nothing, so the copy is left in place.
        try:
            created = os.fstat(fd).st_ino
        except OSError:
            created = 0
        if os.name == "nt":
            close_fd()
        try:
            if created and dst.stat().st_ino == created:
                dst.unlink()
        except OSError:
            pass
        return {"error": f"could not create destination safely: {exc}"}
    finally:
        close_fd()
    try:
        shutil.copystat(src, dst)
    except OSError:
        pass
    try:
        src.unlink()
    except OSError as exc:
        return {
            "error": f"destination was created but source could not be removed: {exc}",
            "destination": destination,
        }
    result: Dict[str, Any] = {
        "moved": source,
        "destination": destination,
        "warning": "update any path-qualified wikilinks that still name the old path",
    }
    result.update(_bookkeep(vault, "move", destination, f"{source} -> [[{destination[:-3]}]]"))
    return result


_REQUIRED_FM_KEYS = ("type", "date", "tags", "ai-first")
_YAML_LINE_RE = re.compile(r"^(?:[A-Za-z0-9_-]+[ \t]*:|[ \t]+\S|-[ \t])")


def _second_frontmatter_line(note_body: str) -> Optional[int]:
    """1-based line in `note_body` where a second frontmatter block opens, or None.

    #458: a note written with two blocks parses only the first, so the second
    block's fields are silently lost. A block here is a `---` line, then only
    YAML-shaped lines, then a `---` line, holding at least two of the required
    keys, outside code fences. A horizontal rule around prose is never one.
    """
    lines = note_body.splitlines()
    fence = ""
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        marker = re.match(r"^[ \t]*(```|~~~)", line)
        if marker:
            fence = "" if fence == marker.group(1) else (fence or marker.group(1))
        elif not fence and line == "---":
            end = next((j for j in range(i + 1, len(lines)) if lines[j].rstrip() == "---"), None)
            if end is not None:
                inner = [x for x in lines[i + 1:end] if x.strip()]
                keys = {m.group(1) for x in inner if (m := _FM_KEY_START_RE.match(x))}
                if inner and all(_YAML_LINE_RE.match(x) for x in inner) and \
                        len(keys & set(_REQUIRED_FM_KEYS)) >= 2:
                    return i + 1
        i += 1
    return None


def validate_note(rel: str) -> Dict[str, Any]:
    """Check a note against the AI-first rule and for unresolved wikilinks.

    Returns {path, ok, issues}. Issues cover missing frontmatter, missing
    required keys (type/date/tags/ai-first), a second frontmatter block in the
    body, a missing or empty AI preamble, and `[[wikilinks]]` whose target note
    does not exist in the vault.
    """
    vault = resolve_vault()
    rel = (rel or "").strip()
    if not rel:
        return {"error": "path is required"}
    target = _resolve_in_vault(vault, rel)
    if target is None:
        return {"error": "path is outside the vault"}
    text = _read_safe(target)
    if text is None:
        return {"error": f"not found: {rel}"}

    parts = PurePosixPath(rel).parts
    first = parts[0].lower() if parts else ""
    # These are documented exceptions in ai-first-rules.md, not knowledge
    # notes. The old MCP validator contradicted the spec and reported every
    # kanban board as broken because a preamble would become a phantom column.
    if (
        (len(parts) == 1 and target.name in _VALIDATION_EXEMPT_ROOT_FILES)
        or first in {"raw", "templates", "boards", "logs"}
        or "kanban-plugin: board" in text[:1_000]
    ):
        return {"path": rel, "ok": True, "issues": [], "exempt": True}

    issues: List[str] = []
    fm_lines, note_body, had_fm = _split_frontmatter(text)
    fmtext = "\n".join(fm_lines)
    if not had_fm:
        issues.append("missing frontmatter block")
    for key in _REQUIRED_FM_KEYS:
        if not re.search(rf"(?mi)^{key}:", fmtext):
            issues.append(f"missing frontmatter key: {key}")
    second = _second_frontmatter_line(note_body)
    if second is not None:
        line = text[: len(text) - len(note_body)].count("\n") + second
        issues.append(
            f"second frontmatter block at line {line}; only the first block is "
            "parsed, so merge its fields into it"
        )
    preambles = list(_PREAMBLE_RE.finditer(note_body))
    if not preambles:
        issues.append(f"missing '## {_PREAMBLE_HEADING}' preamble")
    else:
        # Count only consecutive headings at the start of this note's preamble.
        # NotebookLM bundles legitimately embed complete source notes, each with
        # its own preamble later in the body; those are not duplicates of the
        # outer note. The real corruption is repeated empty headings before the
        # first summary sentence.
        duplicate_count = 1
        cursor = preambles[0].end()
        while True:
            remainder = note_body[cursor:].lstrip("\r\n \t")
            repeated = _PREAMBLE_RE.match(remainder)
            if not repeated:
                break
            duplicate_count += 1
            cursor = len(note_body) - len(remainder) + repeated.end()
        if duplicate_count > 1:
            issues.append(f"duplicate future-agent preambles: found {duplicate_count}")
        after = note_body[cursor:]
        first_line = next((line.strip() for line in after.splitlines() if line.strip()), "")
        # A callout preamble continues on `> ` lines, so a bare `>` is as empty
        # as a blank line under a heading.
        if not first_line.lstrip(">").strip() or first_line.startswith("##"):
            issues.append("future-agent preamble is empty")
    index = _stem_index(vault)
    seen = set()
    for link in _wikilinks(text):
        norm = _norm_link(link)
        if norm not in index and norm not in seen:
            seen.add(norm)
            issues.append(f"unresolved wikilink: [[{link}]]")
    return {"path": rel, "ok": not issues, "issues": issues}


def backlinks(target: str) -> Dict[str, Any]:
    """Find every note that links to `target` via [[wikilink]].

    `target` may be a note title/stem/alias or a vault-relative path (aliases
    `[[Note|alias]]` and folder-qualified links `[[folder/Note]]` are handled).
    A name that matches several notes returns candidates instead of guessing.
    When the target is one of several notes sharing a stem, only links that
    name its folder or a unique alias count, because a bare `[[Name]]` could
    mean any of them.
    """
    vault = resolve_vault()
    key = (target or "").strip()
    if not key:
        return {"error": "target is required"}
    idx = _note_name_index(vault)
    hit, cands = _resolve_note_ref(idx, key)
    if hit is None and len(cands) > 1:
        return {"target": key, **_ambiguous_error(key, cands)}
    if hit is not None:
        stem = _norm_link(idx["paths"][hit])
        shared = len(idx["names"].get(stem, ())) > 1
        # Bare links through a frontmatter alias count when that alias belongs
        # only to this note; a shared alias stays ambiguous, like a shared stem.
        unique_aliases = {
            name for name, owners in idx["names"].items()
            if owners == {hit} and name != stem
        }
    else:  # no live note: still report links to the wanted note, as before
        stem = _norm_link(Path(key).name if "/" in key or key.endswith(".md") else key)
        shared = False
        unique_aliases = set()
    full = _nfc(hit[:-3]).lower() if hit else ""
    refs: List[str] = []
    for i, md in enumerate(_iter_notes(vault)):
        if i >= _MAX_FILES_SCANNED:
            break
        rel = md.relative_to(vault).as_posix()
        if (rel == hit) if hit else (md.stem.lower() == stem):  # not the note itself
            continue
        text = _read_safe(md, limit=_MAX_FILE_BYTES) or ""
        links = _wikilinks(text)
        if shared:
            found = any(_nfc(link.strip("/")).lower().removesuffix(".md") == full
                        for link in links)
        else:
            found = any(_norm_link(link) == stem for link in links)
        if found or any("/" not in link and _norm_link(link) in unique_aliases for link in links):
            refs.append(rel)  # forward slashes on every OS, like the candidates
    out: Dict[str, Any] = {"target": stem, "count": len(refs), "backlinks": sorted(refs)}
    if shared:
        out["note"] = (
            "several notes share this name; only links that name the folder "
            f"(like [[{hit[:-3]}]]){' or a unique alias' if unique_aliases else ''} were counted"
        )
    return out


def vault_health() -> Dict[str, Any]:
    """Bounded structural health summary of the vault.

    Reports counts plus capped samples of orphan notes (no inbound or outbound
    links), wanted notes (a link exists but the target note does not - a
    wishlist, not an error), and notes with no frontmatter. Bounded by the same
    file cap as search so it stays fast.
    """
    vault = resolve_vault()
    index = _stem_index(vault)
    note_paths: Dict[str, str] = {}
    missing_fm: List[str] = []
    wanted: List[Dict[str, str]] = []
    linked_to: set = set()
    has_outbound: set = set()
    count = 0
    for i, md in enumerate(_iter_notes(vault)):
        if i >= _MAX_FILES_SCANNED:
            break
        count += 1
        rel = str(md.relative_to(vault))
        note_paths[md.stem.lower()] = rel
        text = _read_safe(md, limit=_MAX_FILE_BYTES) or ""
        if not text.lstrip().startswith("---"):
            if len(missing_fm) < 10:
                missing_fm.append(rel)
        links = _wikilinks(text)
        if links:
            has_outbound.add(md.stem.lower())
        for link in links:
            norm = _norm_link(link)
            linked_to.add(norm)
            if norm not in index and len(wanted) < 10:
                wanted.append({"in": rel, "link": link})
    # Home.md and _CLAUDE.md are entry points nothing links to, exempt from the
    # orphan check in scripts/vault_health.py too (#344).
    orphans = [
        p for s, p in note_paths.items()
        if s not in linked_to and s not in has_outbound and p not in ("Home.md", "_CLAUDE.md")
    ]
    return {
        "notes_scanned": count,
        "capped": count >= _MAX_FILES_SCANNED,
        "orphans": {"count": len(orphans), "sample": sorted(orphans)[:10]},
        "wanted_notes": {"count": len(wanted), "sample": wanted},
        "missing_frontmatter": {"count": len(missing_fm), "sample": missing_fm},
    }


# Commands not worth exposing over MCP: meta/setup, Claude-only Google Calendar
# connector commands, and the niche ones flagged on Issue #60 (challenge, health).
_EXCLUDED_SKILLS = {
    "create-command",
    "obsidian-init",
    "obsidian-export",
    "obsidian-visualize",
    "obsidian-challenge",
    "obsidian-health",
    "obsidian-calendar",
    "obsidian-agenda",
    "obsidian-meeting",
    "obsidian-schedule",
}


def list_skills(query: str = "") -> List[Dict[str, Any]]:
    """List the obsidian-second-brain commands exposable as skills (name + description).

    With a query, return only the skills whose name or description holds a query
    word, best match first. A word matches the start of a word in the skill, so
    "contradiction" finds "contradictions". A match in the name counts double.
    A query word found in every skill (such as "obsidian", in most names) is
    ignored, since it tells the skills apart no better than no word at all. A
    query with no word left after that returns the full list."""
    cmds = _commands_dir()
    if cmds is None or not cmds.is_dir():
        return []
    out: List[Dict[str, Any]] = []
    for md in sorted(cmds.glob("*.md")):
        name = md.stem
        if name in _EXCLUDED_SKILLS:
            continue
        meta, _ = _parse_command(md)
        out.append(
            {
                "name": name,
                "description": meta.get("description", ""),
                "category": meta.get("category", ""),
            }
        )
    terms = _query_terms(query or "")
    if not terms:
        return out
    indexed = [(s, _skill_words(s["name"]), _skill_words(s["description"])) for s in out]
    terms = [
        t for t in terms
        if not all(_word_hit(t, n) or _word_hit(t, d) for _, n, d in indexed)
    ]
    if not terms:
        return out
    scored = []
    for skill, name_words, desc_words in indexed:
        score = sum(
            2 if _word_hit(t, name_words) else 1 if _word_hit(t, desc_words) else 0
            for t in terms
        )
        if score:
            scored.append((-score, skill["name"], skill))
    scored.sort(key=lambda row: (row[0], row[1]))
    return [skill for _, _, skill in scored]


def _skill_words(text: str) -> set:
    return {w for w in re.split(r"\W+", (text or "").lower()) if w}


def _word_hit(term: str, words: set) -> bool:
    return any(w.startswith(term) for w in words)


def skills_listing(query: str = "") -> Dict[str, Any]:
    """The obsidian_list_skills reply: every skill, or the ranked matches for a query."""
    q = (query or "").strip()
    everything = list_skills()
    if not q:
        return {"skills": everything}
    matched = list_skills(q)
    out: Dict[str, Any] = {
        "query": q,
        "matched": len(matched),
        "total": len(everything),
        "skills": matched,
    }
    if not matched:
        out["hint"] = (
            "No skill matched. Try other words, or call obsidian_list_skills "
            f"with no query to see all {len(everything)}."
        )
    return out


def get_skill(name: str) -> Dict[str, Any]:
    """Return a command's playbook (instructions) so the agent can run the skill."""
    name = (name or "").strip().lstrip("/")
    if not name:
        return {"error": "name is required"}
    # Path-traversal guard: skill names are flat slugs (alphanumerics, '-' and '_').
    # Rejecting separators and dots stops a crafted name like "../../etc/passwd" from
    # escaping the commands/ dir, since lstrip("/") alone does not remove ".." segments.
    if not all(c.isalnum() or c in "-_" for c in name):
        return {"error": f"unknown skill: {name}"}
    if name in _EXCLUDED_SKILLS:
        return {"error": f"skill '{name}' is not exposed over MCP"}
    cmds = _commands_dir()
    md = (cmds / f"{name}.md") if cmds else None
    if md is None or not md.is_file():
        return {"error": f"unknown skill: {name}"}
    meta, body = _parse_command(md)
    note = (
        "Run this skill using the MCP tools on this server for vault I/O: "
        "obsidian_search (find/recall), obsidian_read_note (paginated read to EOF), "
        "obsidian_backlinks (graph), "
        "obsidian_update_note (append to, or set frontmatter on, an EXISTING note - "
        "use this whenever a step says update, rewrite, or integrate), "
        "obsidian_replace_text (exact guarded patch of an EXISTING note), "
        "obsidian_move_note (graduate an Inbox note without overwriting), "
        "obsidian_save_note / obsidian_capture (create a NEW note, with optional path), "
        "obsidian_validate_note (check a note before or after a write). "
        "For broad rewrites, use multiple exact patches or report that the operation "
        "needs direct filesystem access; never approximate it with a duplicate note. "
        "Follow the steps below."
    )
    return {
        "name": name,
        "description": meta.get("description", ""),
        "instructions": f"{note}\n\n{body.strip()}",
    }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _iter_notes(vault: Path):
    """Yield vault notes newest-first (modified time). Deterministic on purpose:
    every consumer of this iterator caps its scan, and a cap that bites must
    drop the oldest notes, never a random filesystem-order slice."""
    found = []
    for md in vault.rglob("*.md"):
        parts = md.relative_to(vault).parts
        if any(p.lower() in _SKIP_DIRS or p.lower().endswith("templates") for p in parts):
            continue
        # Drawings are JSON blobs in .md clothing; the semantic index skips them,
        # so the lexical scan does too - one universe for every mode.
        if md.name.endswith(".excalidraw.md"):
            continue
        try:
            found.append((md.stat().st_mtime, md))
        except OSError:
            continue  # dangling symlink or race: a ghost must not kill the scan
    found.sort(key=lambda t: t[0], reverse=True)
    for _, md in found:
        yield md


def _commands_dir() -> Optional[Path]:
    """Locate the skill's commands/ dir: env override, else repo root relative to this file."""
    env = os.environ.get("OBSIDIAN_COMMANDS_DIR", "").strip()
    if env:
        p = Path(env).expanduser()
        return p if p.is_dir() else None
    # this file: <repo>/integrations/obsidian-mcp-server/vault_ops.py
    candidate = Path(__file__).resolve().parents[2] / "commands"
    return candidate if candidate.is_dir() else None


def _parse_command(md: Path):
    """Split a command file into (frontmatter dict, body). Minimal YAML, no deps."""
    text = _read_safe(md) or ""
    meta: Dict[str, Any] = {}
    body = text
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            fm = text[3:end]
            body = text[end + 4 :]
            for line in fm.splitlines():
                if ":" in line and not line.lstrip().startswith(("-", "#", "[")):
                    key, _, val = line.partition(":")
                    meta[key.strip()] = val.strip().strip('"').strip("'")
    return meta, body


def _snippet(text: str, terms: List[str]) -> str:
    low = text.lower()
    pos = min((low.find(t) for t in terms if low.find(t) >= 0), default=-1)
    if pos < 0:
        return text.strip()[:_SNIPPET_CHARS]
    start = max(0, pos - _SNIPPET_CHARS // 2)
    return text[start : start + _SNIPPET_CHARS].replace("\n", " ").strip()


def _write_atomic(path: Path, text: str) -> None:
    """Write via temp file + os.replace, preserving the target's mode.

    Both write paths here run over a live MCP connection, so a client timeout or
    a crash mid-write would otherwise leave a half-written note with no backup.
    Mirrors scripts/note_io.write_exact, which the vault scripts already use.
    """
    import os as _os
    import tempfile
    keep_mode = None
    try:
        keep_mode = path.stat().st_mode
    except OSError:
        pass
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".{}.".format(path.name), suffix=".tmp")
    try:
        with _os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        if keep_mode is not None:
            Path(tmp).chmod(keep_mode)
        Path(tmp).replace(path)
    except BaseException:
        try:
            Path(tmp).unlink()
        except OSError:
            pass
        raise


# Mirrors scripts/note_io.NoteChangedError and write_exact_if_unchanged (#217).
# Kept as a copy for the same reason as the skip set above: this module ships
# standalone in the MCP server and must not import from scripts/.
# tests/test_concurrent_writes.py pins the two together so they cannot drift.
_NOTE_CHANGED_HINT = (
    "changed on disk since this tool read it - refusing to overwrite. Another "
    "writer (a scheduled agent, a second session, or a sync client) edited it; "
    "read the note again and redo the change."
)


def _unchanged_since(path: Path, expected: str) -> bool:
    """Does the note still hold the text this call read?

    The window inside one tool call is short, but it is enough: two calls that
    overlap both read the old note, both build a new one from it, and both
    writes succeed - the second silently discards the first. Whichever call
    writes second now sees the other's bytes on disk and refuses, so the loss
    is reported to the caller that can still redo it rather than vanishing.

    Compared through _read_safe so both reads normalise identically (utf-8-sig,
    same truncation limit). This covers the note itself; the bookkeeping
    appends to index.md and log.md carry the same race and are not guarded here.
    """
    return _read_safe(path) == expected


def _resolve_in_vault(vault: Path, rel: str) -> Optional[Path]:
    """Resolve a vault-relative path, refusing anything that escapes the vault.

    A security boundary, so it lives in exactly one place. It was previously
    inlined identically in read_note, update_note, and validate_note; the next
    tool to forget a line would have reintroduced traversal silently.
    """
    target = (vault / rel).resolve()
    if vault != target and vault not in target.parents:
        return None
    return target


def _read_safe(path: Path, *, limit: int = 4_000_000) -> Optional[str]:
    # utf-8-sig, matching every sibling reader (vault_health, vault_stats,
    # link_graph, export_okf). Plain utf-8 leaves a BOM glued to the first line,
    # which breaks frontmatter detection and shows up in every snippet this
    # server surfaces. Windows editors and several sync tools emit BOMs.
    try:
        if not path.is_file():
            return None
        return path.read_text(encoding="utf-8-sig", errors="replace")[:limit]
    except OSError:
        return None


def _slug(text: str) -> str:
    s = re.sub(r"[^\w\s-]", "", text).strip().lower()
    s = re.sub(r"[\s_-]+", "-", s)
    return s[:80] or "untitled"


_WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)")
# Fenced blocks and inline code are quotation, not linkage: the bootstrapped
# _CLAUDE.md demonstrates [[Related Project]] [[Person]] inside a fence, log
# pointers ship their entry template in one, and doc notes demo [[wikilinks]]
# in backticks. Counting those made them persistent false-positive wanted
# notes in vault_health and false "unresolved wikilink" validation issues.
# Same stripping the CLI applies (scripts/vault_health.py _strip_code, #82,
# extended by #93); this server had the same gap. Deliberately the CLI's
# exact scope: triple-backtick fences and single-backtick spans (tilde
# fences and multi-backtick spans are a separate gap shared with the CLI).
_CODE_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]*`")


def _wikilinks(text: str) -> List[str]:
    """Return the raw target of each [[wikilink]] (before any | alias or # anchor),
    ignoring links quoted inside fenced code blocks or inline code spans.

    A trailing backslash is dropped: it is the escape of the alias pipe inside
    a Markdown table cell (`[[Note\\|alias]]`), not part of the target. Same
    handling as scripts/vault_health.py (#344)."""
    stripped = _INLINE_CODE_RE.sub("", _CODE_FENCE_RE.sub("", text))
    return [m.group(1).strip().rstrip("\\").strip() for m in _WIKILINK_RE.finditer(stripped)]


def _nfc(s: str) -> str:
    """Canonical Unicode form, matching vault_health._nfc.

    macOS stores filenames decomposed (NFD) while a typed wikilink is usually
    composed (NFC), so an accented title compares unequal without this and the
    note is reported as a false orphan. Fixed in vault_health and link_graph by
    PR #161; this server had the same gap.
    """
    return unicodedata.normalize("NFC", s)


def _norm_link(link: str) -> str:
    """Normalize a wikilink target to a comparable note stem (basename, lowercased)."""
    return _nfc(link.split("/")[-1].strip()).lower()


def _frontmatter_aliases(text: str) -> List[str]:
    """Parse scalar, inline-list, and block-list aliases without PyYAML."""
    fm_lines, _, had_fm = _split_frontmatter(text)
    if not had_fm:
        return []
    aliases: List[str] = []
    collecting = False
    for line in fm_lines:
        if collecting:
            item = re.match(r"^[ \t]*-[ \t]+(.+?)\s*$", line)
            if item:
                aliases.append(item.group(1).strip().strip("'\""))
                continue
            if line.strip() and not line.startswith((" ", "\t")):
                collecting = False
        match = re.match(r"^aliases:\s*(.*?)\s*$", line, re.I)
        if not match:
            continue
        raw = match.group(1).strip()
        if not raw:
            collecting = True
        elif raw.startswith("[") and raw.endswith("]"):
            aliases.extend(
                item.strip().strip("'\"")
                for item in raw[1:-1].split(",")
                if item.strip()
            )
        else:
            aliases.append(raw.strip("'\""))
    return [alias for alias in aliases if alias]


def _stem_index(vault: Path) -> Dict[str, str]:
    """Map every note stem and frontmatter alias to its path (bounded)."""
    idx: Dict[str, str] = {}
    for i, md in enumerate(_iter_notes(vault)):
        if i >= _MAX_FILES_SCANNED:
            break
        rel = str(md.relative_to(vault))
        idx[_nfc(md.stem).lower()] = rel
        head = _read_safe(md, limit=8_000) or ""
        for alias in _frontmatter_aliases(head):
            idx[_norm_link(alias)] = rel
    return idx


def _split_frontmatter(text: str):
    """Split into (frontmatter_lines, body, had_frontmatter).

    frontmatter_lines excludes the --- fences; body is everything after them.
    Preserves raw lines so unknown/list keys survive a round-trip untouched.
    """
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            fm = text[3:end].strip("\n")
            body = text[end + 4 :]
            return fm.splitlines(), body, True
    return [], text, False


# YAML single quotes escape by doubling. Double quotes allow backslash escapes.
_QUOTED_SCALAR_RE = re.compile(
    r"'(?:[^']|'')*'"
    r'|"(?:[^"\\]|\\(?:[0abtnvfre "/\\N_LP]|x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}))*"'
)
# A flow item cannot start with ':' or contain another collection or a '?'.
_PLAIN_ITEM_RE = re.compile(r"[^,:\[\]{}?][^,\[\]{}?]*")
_EDIT_KEY_RE = re.compile(r"""^(?P<quote>['"]?)(?P<key>[A-Za-z0-9_-]+)(?P=quote)[ \t]*:""")


def _needs_quotes(value: str) -> bool:
    return (not value or bool(re.match(r"[\[\]{}#&*!|>'\"%@`,]|[-?:](?:\s|$)", value))
            or ": " in value or value.endswith(":") or " #" in value)


def _inline_list_end(value: str) -> int:
    """End of a flat YAML list of scalars, or zero for unsupported syntax.

    Consume quoted items whole: commas, brackets and hashes in a quoted
    wikilink are data. A bare `[Issue #42]` would comment out the closing ].
    """
    if not value.startswith("["):
        return 0
    i = 1
    while i < len(value):
        if value[i] == "]":  # empty list or trailing comma
            return i + 1
        if value[i] == " ":
            i += 1
            continue
        item = _QUOTED_SCALAR_RE.match(value, i)
        if not item:
            item = _PLAIN_ITEM_RE.match(value, i)
            if not item or _needs_quotes(item.group().rstrip()):
                return 0
        i = item.end()
        while i < len(value) and value[i] == " ":
            i += 1
        if i == len(value) or value[i] not in ",]":
            return 0
        if value[i] == "]":
            return i + 1
        i += 1
    return 0


def _yaml_value(value: str) -> str:
    """`value` as it can stand after `key: `, quoted only when YAML needs it.

    Bare numbers, dates, booleans, inline lists and values that are already
    quoted stay as they are."""
    v = value.strip()
    if any(ord(c) < 32 for c in v):
        return json.dumps(v, ensure_ascii=False)
    if _QUOTED_SCALAR_RE.fullmatch(v) or (v.startswith("[") and _inline_list_end(v) == len(v)):
        return v
    if not _needs_quotes(v):
        return v
    if '"' in v or "\\" in v:
        return "'" + v.replace("'", "''") + "'"
    return f'"{v}"'


def _field_continues(lines: List[str], start: int) -> bool:
    """A blank or comment line can separate a key from its block value."""
    for i in range(start, len(lines)):
        line = lines[i]
        if line.strip() and not line.lstrip().startswith("#"):
            return bool(re.match(r"[ \t]|-(?:[ \t]|$)", line))
    return False


def _apply_fields(fm_lines: List[str], fields: Dict[str, str]) -> List[str]:
    """Prepare the whole edit on a copy. Refuse unsafe replacements before any write."""
    lines = list(fm_lines)
    remaining = {key: _yaml_value(value) for key, value in fields.items()}
    blocked = []
    for i, line in enumerate(lines):
        m = _EDIT_KEY_RE.match(line)
        if not m or m["key"] not in remaining:
            continue
        key = m["key"]
        value = remaining.pop(key)
        raw = line[m.end():].lstrip()
        suffix = ""
        # Replacing an anchor could also break aliases in unrelated fields.
        if raw.startswith(("{", "|", ">", "&", "*", "!")) or _field_continues(lines, i + 1):
            blocked.append(key)
            continue
        if raw.startswith("["):
            end = _inline_list_end(raw)
            suffix = raw[end:]
            # Only a recognized list can replace a list. Keep any trailing comment.
            if not end or not value.startswith("[") or not re.fullmatch(r"[ \t]*(?:#.*)?", suffix):
                blocked.append(key)
                continue
        lines[i] = f"{m.group()} {value}{suffix}"
    if blocked:
        raise ValueError(
            f"Cannot safely replace {', '.join(blocked)}. Inline lists require a flat list. "
            "Use obsidian_replace_text for other complex values. Nothing was changed."
        )
    for k, v in remaining.items():
        lines.append(f"{k}: {v}")
    return lines


# ---------------------------------------------------------------------------
# Structured query, batch read, link path
# ---------------------------------------------------------------------------

_QUERY_DEFAULT_LIMIT = 20
_QUERY_MAX_LIMIT = 100
_QUERY_HEAD_CHARS = 16_000
_QUERY_SORTS = ("updated", "date", "title")
_FM_KEY_RE = re.compile(r"^([A-Za-z0-9_-]+):[ \t]*(.*?)\s*$")
_ISO_DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _fm_unquote(value: str) -> str:
    v = value.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
        v = v[1:-1]
    return v.strip()


def _fm_fields(text: str) -> Dict[str, Any]:
    """Parse top-level frontmatter into {key: str | list[str]} without PyYAML.

    Scalars stay strings, inline lists and block lists become lists, nested
    mappings are skipped. Enough for filtering; never used to rewrite a note."""
    fm_lines, _, had = _split_frontmatter(text)
    out: Dict[str, Any] = {}
    if not had:
        return out
    i = 0
    while i < len(fm_lines):
        m = _FM_KEY_RE.match(fm_lines[i])
        i += 1
        if not m:
            continue
        key, raw = m.group(1), m.group(2)
        if not raw:
            items: List[str] = []
            while i < len(fm_lines):
                item = re.match(r"^[ \t]*-[ \t]+(.+?)\s*$", fm_lines[i])
                if not item:
                    break
                items.append(_fm_unquote(item.group(1)))
                i += 1
            if items:
                out[key] = items
            continue
        if raw.startswith("[") and raw.endswith("]") and not raw.startswith("[["):
            out[key] = [_fm_unquote(p) for p in raw[1:-1].split(",") if p.strip()]
        else:
            out[key] = _fm_unquote(raw)
    return out


def _fm_norm(value: Any) -> str:
    """Comparable form of a scalar: unquoted, [[link]] unwrapped, NFC, lowercase."""
    v = _fm_unquote(str(value))
    if v.startswith("[[") and v.endswith("]]"):
        v = v[2:-2].split("|", 1)[0].split("#", 1)[0]
    return _nfc(v.strip()).lower()


def _fm_day(value: Any) -> str:
    """The YYYY-MM-DD at the start of a frontmatter value, or ''."""
    if not isinstance(value, str):
        return ""
    m = _ISO_DAY_RE.match(value.strip())
    return m.group(0) if m else ""


def _check_day(name: str, value: Optional[str]) -> Optional[str]:
    """Return the normalized YYYY-MM-DD, '' when unset. Raises ValueError if bad."""
    if value is None or not str(value).strip():
        return ""
    day = _fm_day(str(value))
    try:
        datetime.strptime(day, "%Y-%m-%d")
    except ValueError:
        raise ValueError(f"{name} must be an ISO date like 2026-12-01") from None
    return day


def query_notes(
    *,
    type: Optional[str] = None,
    tags: Optional[List[str]] = None,
    status: Optional[str] = None,
    fields: Optional[Dict[str, str]] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    changed_since: Optional[str] = None,
    folder: Optional[str] = None,
    sort: str = "updated",
    limit: int = _QUERY_DEFAULT_LIMIT,
    include_faded: bool = False,
) -> Dict[str, Any]:
    """Filter notes by frontmatter. Same skip set and file cap as search."""
    vault = resolve_vault()
    try:
        d_from = _check_day("date_from", date_from)
        d_to = _check_day("date_to", date_to)
        d_changed = _check_day("changed_since", changed_since)
    except ValueError as exc:
        return {"error": str(exc)}
    if sort not in _QUERY_SORTS:
        return {"error": f"sort must be one of: {', '.join(_QUERY_SORTS)}"}
    if not isinstance(limit, int) or isinstance(limit, bool):
        return {"error": "limit must be an integer"}
    limit = max(1, min(limit, _QUERY_MAX_LIMIT))
    if fields is not None and not isinstance(fields, dict):
        return {"error": "fields must be an object of field: value"}
    if tags is not None and not isinstance(tags, list):
        return {"error": "tags must be a list"}

    want_type = _fm_norm(type) if type else ""
    want_status = _fm_norm(status) if status else ""
    want_tags = {_fm_norm(t).lstrip("#") for t in (tags or []) if str(t).strip()}
    want_fields = {str(k): _fm_norm(v) for k, v in (fields or {}).items()}
    prefix = (folder or "").strip().replace("\\", "/").strip("/")
    prefix = _nfc(prefix).lower()

    rows: List[Dict[str, Any]] = []
    for i, md in enumerate(_iter_notes(vault)):
        if i >= _MAX_FILES_SCANNED:
            break
        rel = md.relative_to(vault).as_posix()
        if prefix:
            low = _nfc(rel).lower()
            if not (low == prefix or low.startswith(prefix + "/")):
                continue
        if _resolve_in_vault(vault, rel) is None:
            continue  # a symlink pointing outside the vault
        text = _read_safe(md, limit=_QUERY_HEAD_CHARS)
        if text is None:
            continue
        fm = _fm_fields(text)
        note_type = fm.get("type") if isinstance(fm.get("type"), str) else ""
        note_status = fm.get("status") if isinstance(fm.get("status"), str) else ""
        if want_type and _fm_norm(note_type) != want_type:
            continue
        if want_status:
            if _fm_norm(note_status) != want_status:
                continue
        elif not include_faded and _fm_norm(note_status) in _STALE_STATUSES:
            continue
        raw_tags = fm.get("tags", [])
        note_tags = [raw_tags] if isinstance(raw_tags, str) and raw_tags else list(raw_tags)
        if want_tags and not want_tags <= {_fm_norm(t).lstrip("#") for t in note_tags}:
            continue
        ok = True
        for key, want in want_fields.items():
            have = fm.get(key)
            if have is None:
                ok = False
            elif isinstance(have, list):
                ok = want in {_fm_norm(h) for h in have}
            else:
                ok = _fm_norm(have) == want
            if not ok:
                break
        if not ok:
            continue
        day = _fm_day(fm.get("date"))
        if d_from or d_to:
            if not day or (d_from and day < d_from) or (d_to and day > d_to):
                continue
        updated = _fm_day(fm.get("updated"))
        held = updated or day
        if not held:
            try:
                held = datetime.fromtimestamp(md.stat().st_mtime).strftime("%Y-%m-%d")
            except OSError:
                held = ""
        if d_changed and (not held or held < d_changed):
            continue
        rows.append({
            "path": rel,
            "title": md.stem,
            "type": note_type or None,
            "date": day or None,
            "updated": updated or None,
            "status": note_status or None,
            "tags": note_tags,
            "_held": held,
        })

    if sort == "title":
        rows.sort(key=lambda r: (r["title"].lower(), r["path"]))
    else:
        field = "_held" if sort == "updated" else "date"
        rows.sort(key=lambda r: r["path"])
        rows.sort(key=lambda r: r[field] or "", reverse=True)
    total = len(rows)
    out_rows = [{k: v for k, v in r.items() if k != "_held"} for r in rows[:limit]]
    return {
        "total": total,
        "returned": len(out_rows),
        "truncated": total > len(out_rows),
        "results": out_rows,
    }


_BATCH_MAX_PATHS = 20
_BATCH_NOTE_CHARS = 8_000
_BATCH_TOTAL_CHARS = 60_000


def read_notes(paths: List[str]) -> Dict[str, Any]:
    """Read several notes in one call, each through read_note (same confinement).

    One bad path reports its own error and never fails the batch. Each note is
    cut at _BATCH_NOTE_CHARS and the whole call at _BATCH_TOTAL_CHARS; a cut
    note carries `truncated` and `next_offset` for obsidian_read_note."""
    if not isinstance(paths, list) or not paths:
        return {"error": "paths must be a non-empty list"}
    if len(paths) > _BATCH_MAX_PATHS:
        return {"error": f"at most {_BATCH_MAX_PATHS} paths per call, got {len(paths)}"}
    remaining = _BATCH_TOTAL_CHARS
    notes: List[Dict[str, Any]] = []
    skipped = 0
    for p in paths:
        if not isinstance(p, str):
            notes.append({"path": str(p), "error": "path must be a string"})
            continue
        if remaining < 1:
            notes.append({"path": p, "skipped": "total character cap reached"})
            skipped += 1
            continue
        res = read_note(p, offset=0, limit=min(_BATCH_NOTE_CHARS, remaining))
        if "error" in res:
            notes.append({"path": p, "error": res["error"]})
            continue
        remaining -= len(res["content"])
        notes.append({
            "path": res["path"],
            "content": res["content"],
            "total_chars": res["total_chars"],
            "truncated": res["truncated"],
            "next_offset": res["next_offset"],
        })
    return {
        "notes": notes,
        "truncated": any(n.get("truncated") for n in notes) or skipped > 0,
        "total_char_cap": _BATCH_TOTAL_CHARS,
    }


_PATH_DEFAULT_HOPS = 6
_PATH_MAX_HOPS = 20
_GRAPH_CACHE: Dict[str, Any] = {}
_GRAPH_LOCK = Lock()


def _vault_stamp(vault: Path) -> tuple:
    """Cheap change detector: note count, newest mtime, sum of mtimes."""
    n = newest = total = 0
    for md in vault.rglob("*.md"):
        parts = md.relative_to(vault).parts
        if any(p.lower() in _SKIP_DIRS or p.lower().endswith("templates") for p in parts):
            continue
        try:
            ns = md.stat().st_mtime_ns
        except OSError:
            continue
        n += 1
        total += ns
        newest = max(newest, ns)
    return (n, newest, total)


def _link_index(vault: Path) -> Dict[str, Any]:
    """Adjacency + name index for the vault, rebuilt only when the stamp moves."""
    import link_graph  # scripts/ is on sys.path via osb_env above

    key = str(vault)
    stamp = _vault_stamp(vault)
    with _GRAPH_LOCK:
        hit = _GRAPH_CACHE.get(key)
        if hit and hit["stamp"] == stamp:
            return hit
    graph = link_graph.build_graph(vault)
    paths = {n["path"]: n["title"] for n in graph["nodes"]}
    names: Dict[str, set] = {}
    for rel, title in paths.items():
        names.setdefault(_norm_link(title), set()).add(rel)
        head = _read_safe(vault / rel, limit=8_000) or ""
        for alias in _frontmatter_aliases(head):
            names.setdefault(_norm_link(alias), set()).add(rel)
    links: Dict[tuple, bool] = {}
    adj: Dict[str, set] = {rel: set() for rel in paths}
    for e in graph["edges"]:
        links[(e["from"], e["to"])] = True
        adj[e["from"]].add(e["to"])
        adj[e["to"]].add(e["from"])
    typed: Dict[tuple, List[Dict[str, str]]] = {}
    for e in graph["typed_edges"]:
        typed.setdefault(tuple(sorted((e["from"], e["to"]))), []).append(
            {"type": e["type"], "from": e["from"], "to": e["to"]}
        )
        adj[e["from"]].add(e["to"])
        adj[e["to"]].add(e["from"])
        links.setdefault((e["from"], e["to"]), True)
    entry = {
        "stamp": stamp, "paths": paths, "names": names,
        "adj": {k: sorted(v) for k, v in adj.items()}, "links": links, "typed": typed,
    }
    with _GRAPH_LOCK:
        _GRAPH_CACHE.clear()
        _GRAPH_CACHE[key] = entry
    return entry


def _resolve_note_ref(idx: Dict[str, Any], ref: str) -> tuple:
    """Return (path, None) for one match, (None, [candidates]) otherwise.

    An exact vault-relative path always wins over a title or alias match. The
    matcher itself lives in scripts/link_graph.py, shared with its --scope."""
    import link_graph  # scripts/ is on sys.path via osb_env above

    return link_graph.resolve_note_ref(idx["paths"], idx["names"], ref, _norm_link)


def _ambiguous_error(ref: str, candidates: List[str]) -> Dict[str, Any]:
    """Shared answer when a name matches several notes: list, never pick.

    No tool that returns this has read or written anything."""
    import link_graph

    shown, total = link_graph.cap_candidates(candidates)
    return {
        "ambiguous": True,
        "candidates": shown,
        "candidate_count": total,
        "error": (
            f"'{ref}' matches {total} notes; nothing was read or changed. "
            "Retry with one exact vault-relative path from candidates"
        ),
    }


def _note_name_index(vault: Path) -> Dict[str, Any]:
    """Live-note index in the shape _resolve_note_ref expects: title and alias
    to paths. Same skip set and file cap as search, so `_export/`, `.trash/`
    and the other skipped folders never count as candidates."""
    paths: Dict[str, str] = {}
    names: Dict[str, set] = {}
    for i, md in enumerate(_iter_notes(vault)):
        if i >= _MAX_FILES_SCANNED:
            break
        rel = md.relative_to(vault).as_posix()
        paths[rel] = md.stem
        names.setdefault(_norm_link(md.stem), set()).add(rel)
        head = _read_safe(md, limit=8_000) or ""
        for alias in _frontmatter_aliases(head):
            names.setdefault(_norm_link(alias), set()).add(rel)
    return {"paths": paths, "names": names}


def link_path(source: str, target: str, max_hops: int = _PATH_DEFAULT_HOPS) -> Dict[str, Any]:
    """Shortest chain of links between two notes, with each hop's real direction."""
    vault = resolve_vault()
    if not (source or "").strip() or not (target or "").strip():
        return {"error": "source and target are required"}
    if not isinstance(max_hops, int) or isinstance(max_hops, bool):
        return {"error": "max_hops must be an integer"}
    max_hops = max(1, min(max_hops, _PATH_MAX_HOPS))
    idx = _link_index(vault)
    ends = []
    for label, ref in (("source", source), ("target", target)):
        hit, cands = _resolve_note_ref(idx, ref)
        if hit is None:
            if not cands:
                return {"found": False, "error": f"{label} not found: {ref}"}
            import link_graph

            shown, total = link_graph.cap_candidates(cands)
            out = {
                "found": False,
                "ambiguous": label,
                "message": f"{label} '{ref}' matches {total} notes; pass a vault-relative path",
                "candidates": shown,
            }
            if total > len(shown):
                out["candidate_count"] = total
            return out
        ends.append(hit)
    src, dst = ends
    prev: Dict[str, Optional[str]] = {src: None}
    frontier = [src]
    depth = 0
    while frontier and dst not in prev and depth < max_hops:
        depth += 1
        nxt: List[str] = []
        for node in frontier:
            for nb in idx["adj"].get(node, []):
                if nb not in prev:
                    prev[nb] = node
                    nxt.append(nb)
        frontier = nxt
    if dst not in prev:
        return {
            "found": False,
            "from": src,
            "to": dst,
            "message": f"no chain of links between these notes within {max_hops} hops",
        }
    chain = [dst]
    while prev[chain[-1]] is not None:
        chain.append(prev[chain[-1]])
    chain.reverse()
    steps = []
    for a, b in zip(chain, chain[1:]):
        fwd = (a, b) in idx["links"]
        back = (b, a) in idx["links"]
        steps.append({
            "from": a,
            "to": b,
            "direction": "both" if fwd and back else ("forward" if fwd else "backward"),
            "relations": idx["typed"].get(tuple(sorted((a, b))), []),
        })
    return {
        "found": True,
        "hops": len(steps),
        "from": src,
        "to": dst,
        "path": [{"path": p, "title": idx["paths"][p]} for p in chain],
        "steps": steps,
        "direction_key": "forward: `from` links to `to`; backward: `to` links to `from`",
    }


_NEIGHBORS_DEFAULT_LIMIT = 50
_NEIGHBORS_MAX_LIMIT = 200


def _link_resolves(vault: Path, idx: Dict[str, Any], link: str) -> bool:
    """True when a raw wikilink target names a live note, alias, file or folder.

    Mirrors how the cached graph resolves a link (full path first, then the
    bare name), plus the graph's rule that a link to a real attachment or
    folder is not a broken note link."""
    body = link.split("|", 1)[0].split("#", 1)[0].strip().rstrip("\\").strip("/")
    if body.lower().endswith(".md"):
        body = body[:-3]
    if not body:
        return True
    if "/" in body:
        low = _nfc(body).lower()
        if any(_nfc(p[:-3]).lower() == low for p in idx["paths"]):
            return True
    if idx["names"].get(_norm_link(body)):
        return True
    return (vault / body).exists() or (vault / (body + ".md")).exists()


def _names_folder_of(text: str, hit: str) -> bool:
    """True when a note's text links to `hit` with its folder in the link."""
    full = _nfc(hit[:-3]).lower()
    return any(_nfc(link.strip("/")).lower().removesuffix(".md") == full
               for link in _wikilinks(text))


def neighbors(note: str, limit: int = _NEIGHBORS_DEFAULT_LIMIT) -> Dict[str, Any]:
    """Everything directly linked to one note, read-only.

    Uses the cached link graph of obsidian_path. Several notes sharing a stem
    follow the backlinks rule: only folder-qualified links count as incoming.
    """
    vault = resolve_vault()
    ref = (note or "").strip()
    if not ref:
        return {"error": "note is required"}
    if not isinstance(limit, int) or isinstance(limit, bool):
        return {"error": "limit must be an integer"}
    limit = max(1, min(limit, _NEIGHBORS_MAX_LIMIT))
    idx = _link_index(vault)
    hit, cands = _resolve_note_ref(idx, ref)
    if hit is None:
        if len(cands) > 1:
            return {"note": ref, **_ambiguous_error(ref, cands)}
        return {"error": f"note not found: {ref}"}

    stem = _norm_link(idx["paths"][hit])
    shared = sum(1 for t in idx["paths"].values() if _norm_link(t) == stem) > 1

    def _counts(src: str) -> bool:
        # With a shared stem a bare [[Name]] could mean any twin, so the
        # source must name this note's folder. Same rule as backlinks().
        if not shared:
            return True
        return _names_folder_of(_read_safe(vault / src, limit=_MAX_FILE_BYTES) or "", hit)

    outgoing = sorted(b for (a, b) in idx["links"] if a == hit and b != hit)
    incoming = sorted(a for (a, b) in idx["links"] if b == hit and a != hit and _counts(a))
    typed = []
    for pair in idx["typed"].values():
        for e in pair:
            if e["from"] == hit and e["to"] != hit:
                typed.append({"path": e["to"], "type": e["type"], "direction": "out"})
            elif e["to"] == hit and e["from"] != hit and _counts(e["from"]):
                typed.append({"path": e["from"], "type": e["type"], "direction": "in"})
    typed.sort(key=lambda t: (t["direction"] != "out", t["path"], t["type"]))

    text = _read_safe(vault / hit, limit=_MAX_FILE_BYTES) or ""
    dangling: List[str] = []
    for link in _wikilinks(text):
        name = link.split("|", 1)[0].strip()
        if name and name not in dangling and not _link_resolves(vault, idx, name):
            dangling.append(name)
    dangling.sort()

    out: Dict[str, Any] = {
        "note": hit,
        "outgoing": outgoing[:limit],
        "dangling": dangling[:limit],
        "incoming": incoming[:limit],
        "typed": typed[:limit],
        "counts": {
            "outgoing": len(outgoing), "dangling": len(dangling),
            "incoming": len(incoming), "typed": len(typed),
        },
        "limit": limit,
        "truncated": any(n > limit for n in (len(outgoing), len(dangling),
                                             len(incoming), len(typed))),
    }
    if shared:
        out["note_shared_name"] = (
            "several notes share this name; only links that name the folder "
            f"(like [[{hit[:-3]}]]) were counted as incoming"
        )
    return out


_DAILY_NOTE_CHARS = 8_000
_DAILY_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_OBSIDIAN_STYLE_DIRS = ("people", "projects", "ideas", "knowledge", "companies")


def _today():
    """Local calendar date. One seam so tests can freeze the clock."""
    return datetime.now().date()


def _daily_folder(vault: Path) -> str:
    """Daily folder per references/folder-map.md, as a vault-relative path.

    Order: a Daily row in the vault's _CLAUDE.md folder map, then whichever
    of wiki/daily or Daily exists, then Obsidian-style when the vault has
    Obsidian-style folders and no wiki/, else the wiki-style default."""
    claude = _read_safe(vault / "_CLAUDE.md", limit=200_000) or ""
    for line in claude.splitlines():
        cells = line.split("|")
        if len(cells) < 3 or "daily" not in cells[1].lower():
            continue
        # Two row layouts exist. The shipped template and bootstrap_vault.py
        # write | `Daily/` | One note per day. Named `YYYY-MM-DD.md` |, with
        # the folder first. Hand-written maps may use | Daily note | `path/` |.
        # A folder is a backticked value ending in "/"; a file name like
        # `YYYY-MM-DD.md` in the description is never one (#483).
        first = re.fullmatch(r"\s*`([^`]+?)/`\s*", cells[1])
        if first:
            found = first.group(1)
        else:
            m = re.search(r"`([^`]+?)/?`", cells[2])
            found = m.group(1) if m and not m.group(1).lower().endswith(".md") else ""
        if found and ".." not in found and not found.startswith(("/", "~")):
            return found.strip("/")
    try:
        top = {p.name.lower(): p.name for p in vault.iterdir() if p.is_dir()}
    except OSError:
        top = {}
    wiki = vault / top["wiki"] if "wiki" in top else None
    if wiki is not None:
        for p in wiki.iterdir() if wiki.is_dir() else ():
            if p.is_dir() and p.name.lower() == "daily":
                return f"{top['wiki']}/{p.name}"
    if "daily" in top:
        return top["daily"]
    if "wiki" not in top and any(n in top for n in _OBSIDIAN_STYLE_DIRS):
        return "Daily"
    return "wiki/daily"


def daily_note(date: str = "") -> Dict[str, Any]:
    """Read one day's daily note. Never creates or changes anything."""
    vault = resolve_vault()
    word = (date or "").strip().lower()
    today = _today()
    if word in ("", "today"):
        day = today
    elif word == "yesterday":
        day = today - timedelta(days=1)
    elif _DAILY_DATE_RE.fullmatch(word):
        try:
            day = datetime.strptime(word, "%Y-%m-%d").date()
        except ValueError:
            return {"error": f"not a real date: {date!r}. Use YYYY-MM-DD"}
    else:
        return {"error": f"bad date {date!r}. Use today, yesterday or YYYY-MM-DD"}
    iso = day.isoformat()
    rel = f"{_daily_folder(vault)}/{iso}.md"
    text = _read_safe(vault / rel, limit=4_000_000)
    if text is None:
        return {
            "date": iso, "path": rel, "exists": False,
            "hint": "No daily note for this day yet. Run /obsidian-daily to create it.",
        }
    return {
        "date": iso, "path": rel, "exists": True,
        "content": text[:_DAILY_NOTE_CHARS],
        "truncated": len(text) > _DAILY_NOTE_CHARS,
        "total_chars": len(text),
    }
