# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""Parallel search source. Opt-in extra for the free-mode pool, off by default.

Joins the aggregation pool only when RESEARCH_PARALLEL=1 is set (the caller
checks; see research._free_sources, and the constructor refuses otherwise).
Unset means it never runs and makes no request. PARALLEL_API_KEY alone never
switches it on: the Search MCP needs no key, so the opt-in is the env var, and
the optional key only lifts the anonymous limit (free anonymously at lower rate
limits, a key as a Bearer token unlocks higher ones; the docs publish no number
for the anonymous limit, as of 2026-12, docs.parallel.ai). Parallel runs the
endpoint; the query text is what gets sent. Plain JSON-RPC over the toolkit
http session against the Streamable HTTP endpoint, no MCP SDK, so the
dependency list stays unchanged and the test suite never needs a vendor
package.
"""

from __future__ import annotations

import os
import re

from .. import cache, http
from ..result import Result
from ..source_config import load

MCP_URL = "https://search.parallel.ai/mcp"
# The endpoint answers a bare tools/call, so one search is one request like it
# is for every other source in the pool (verified by hand against the live
# endpoint, 2026-12; no initialize handshake is needed).
PROTOCOL_VERSION = "2025-06-18"
# web_search returns page excerpts (a few thousand chars with newlines). The
# Result contract treats snippet as a one-line preview, and the other sources
# emit short previews, so collapse whitespace and cap to keep the aggregated
# JSON the same size it is for every other source. The heavy full-page path is
# web_reader, not this one.
MAX_SNIPPET_CHARS = 500


def _preview(text: object) -> str | None:
    if not isinstance(text, str):
        return None
    collapsed = re.sub(r"\s+", " ", text).strip()
    if not collapsed:
        return None
    if len(collapsed) > MAX_SNIPPET_CHARS:
        return collapsed[:MAX_SNIPPET_CHARS].rstrip()
    return collapsed


def _tool_error(result: dict) -> str:
    """A tool failure arrives as text content, not as a JSON-RPC error."""
    for block in result.get("content") or []:
        message = _preview(block.get("text"))
        if message:
            return message
    return "web_search failed"


class ParallelSource:
    name = "parallel"

    def __init__(self, retries: int = 1) -> None:
        if os.environ.get("RESEARCH_PARALLEL", "").strip() != "1":
            raise RuntimeError("ParallelSource requires RESEARCH_PARALLEL=1")
        # Optional; it only lifts the rate limit and never enables the source.
        self._key = os.environ.get("PARALLEL_API_KEY", "").strip()
        self._session = http.get_session(retries=retries, backoff=1.0)
        self._ttl = load().cache_ttl_hours

    def search(self, query: str, n: int = 10) -> list[Result]:
        cached = cache.get(self.name, query, ttl_hours=self._ttl)
        if cached is not None:
            return [Result(**r) for r in cached]

        # The shared session's User-Agent carries RESEARCH_CONTACT_EMAIL for the
        # arXiv/CrossRef/OpenAlex polite pools. Parallel gets the bare toolkit
        # name instead, so nothing about the user goes out with the query.
        headers = {
            "User-Agent": http.USER_AGENT_BASE,
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": PROTOCOL_VERSION,
        }
        if self._key:
            # The key travels in a header (never the body) for the higher limit.
            headers["Authorization"] = f"Bearer {self._key}"

        resp = self._session.post(
            MCP_URL,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "web_search",
                    "arguments": {"objective": query, "search_queries": [query]},
                },
            },
            headers=headers,
            timeout=http.DEFAULT_TIMEOUT,
        )
        resp.raise_for_status()
        data = resp.json()

        # JSON-RPC reports a protocol error under `error` and a tool failure
        # under `result.isError`, both with HTTP 200, so neither reaches
        # raise_for_status. Raise so the aggregator warns and caches nothing,
        # the way it does for any other source's failure.
        if "error" in data:
            raise RuntimeError(_preview(data["error"].get("message")) or "JSON-RPC error")
        result = data.get("result") or {}
        if result.get("isError"):
            raise RuntimeError(_tool_error(result))

        results = [
            Result(
                source=self.name,
                title=item.get("title") or "",
                url=item.get("url") or "",
                # The page text arrives as `excerpts`; the first is the preview.
                snippet=_preview((item.get("excerpts") or [None])[0]),
                posted_at=item.get("publish_date") or None,
            )
            # Anonymous calls cannot set max_results (that is a keyed search
            # override), so the pool size is applied here.
            for item in (result.get("structuredContent") or {}).get("results", [])[:n]
            if item.get("url")
        ]
        if results:
            cache.put(self.name, query, results)
        return results


__all__ = ["ParallelSource"]
