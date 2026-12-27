# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""Context.dev web search source. Paid, opt-in extra for ordinary /research free mode.

research.run_free adds it only when is_enabled() is true: RESEARCH_CONTEXTDEV is
exactly "1" and CONTEXT_DEV_API_KEY is nonblank. It is never added with
--academic or by /research-deep. The constructor refuses otherwise, so a key set
for another app alone never sends a request.

Context.dev bills web search at 1 credit per 10 web results (context.dev/pricing,
as of 2026-12). The query text is sent to Context.dev. Plain requests against the
REST API, no SDK, so the dependency list stays unchanged and the test suite never
needs the vendor package.
"""

from __future__ import annotations

import os

import requests

from .. import cache, http
from ..result import Result
from ..source_config import load

API_URL = "https://api.context.dev/v1/search"
FLAG_ENV = "RESEARCH_CONTEXTDEV"
KEY_ENV = "CONTEXT_DEV_API_KEY"
# Every request asks for the same 10 results, so the cache holds one shape per
# query and a smaller n is a slice of it. Highlights are never requested because
# they add credits.
RESULT_CAP = 10
MAX_QUERY_CHARS = 500
MAX_SNIPPET_CHARS = 500

_STATUS_REASONS = {
    400: "invalid request (HTTP 400)",
    401: "key rejected (HTTP 401); check CONTEXT_DEV_API_KEY",
    402: "out of Context.dev credits (HTTP 402, USAGE_EXCEEDED)",
    403: "key not allowed (HTTP 403); check CONTEXT_DEV_API_KEY",
    408: "search timed out (HTTP 408)",
    429: "rate limited (HTTP 429)",
}


def is_enabled() -> bool:
    """The one gate: RESEARCH_CONTEXTDEV exactly "1" and a nonblank CONTEXT_DEV_API_KEY."""
    return os.environ.get(FLAG_ENV) == "1" and bool(os.environ.get(KEY_ENV, "").strip())


def _status_reason(code: int) -> str:
    if code in _STATUS_REASONS:
        return _STATUS_REASONS[code]
    if 500 <= code <= 599:
        return f"server error (HTTP {code})"
    return f"unexpected status (HTTP {code})"


def _clean(value: object, cap: int | None = None) -> str | None:
    """One line of text: whitespace runs become single spaces, then an optional cap."""
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    if cap is not None:
        text = text[:cap].rstrip()
    return text or None


class ContextDevSource:
    name = "contextdev"

    def __init__(self) -> None:
        if not is_enabled():
            raise RuntimeError(f"ContextDevSource requires {FLAG_ENV}=1 and a nonblank {KEY_ENV}")
        self._key = os.environ[KEY_ENV].strip()
        # No retries. A timeout or dropped connection can come after Context.dev has
        # started the search, so a retry could be charged a second time.
        self._session = http.get_session(retries=0)
        self._ttl = load().cache_ttl_hours

    def search(self, query: str, n: int = 10) -> list[Result]:
        # Checked before the cache and before any request: a non-positive n asks for
        # nothing, so it must not reach Context.dev.
        if n <= 0:
            return []
        query = query.strip()
        if not query:
            return []
        if len(query) > MAX_QUERY_CHARS:
            raise RuntimeError(f"query is over {MAX_QUERY_CHARS} characters; not sent")
        cached = cache.get(self.name, query, ttl_hours=self._ttl)
        if cached is not None:
            results = [Result(**r) for r in cached]
        else:
            results = self._request(query)
            # Only nonempty results are cached, so an empty search is asked again next time.
            if results:
                cache.put(self.name, query, results)
        return results[: min(n, RESULT_CAP)]

    def _bearer_auth(self, request: requests.PreparedRequest) -> requests.PreparedRequest:
        # Requests can replace a raw Authorization header with .netrc credentials.
        value = f"Bearer {self._key}"
        requests.utils.check_header_validity(("Authorization", value))
        request.headers["Authorization"] = value
        return request

    def _request(self, query: str) -> list[Result]:
        headers = {
            # The toolkit's bare name. The shared session would otherwise send the contact email.
            "User-Agent": http.USER_AGENT_BASE,
            "Accept": "application/json",
        }
        body = {"query": query, "index": {"id": "web"}, "limit": RESULT_CAP}
        try:
            # Redirects are not followed, so the bearer key cannot reach another host.
            resp = self._session.post(
                API_URL,
                json=body,
                auth=self._bearer_auth,
                headers=headers,
                timeout=http.DEFAULT_TIMEOUT,
                allow_redirects=False,
            )
        except requests.RequestException as e:
            raise RuntimeError(f"request failed ({type(e).__name__}); not retried") from None
        if not 200 <= resp.status_code <= 299:
            raise RuntimeError(f"{_status_reason(resp.status_code)}; not retried")
        try:
            data = resp.json()
        except ValueError:
            raise RuntimeError("response was not JSON; not retried") from None
        items = data.get("results") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise RuntimeError("response had no results list; not retried")

        results: list[Result] = []
        for item in items[:RESULT_CAP]:
            url = item.get("url") if isinstance(item, dict) else None
            url = url.strip() if isinstance(url, str) else ""
            if not url:
                continue
            results.append(
                Result(
                    source=self.name,
                    title=_clean(item.get("title")) or "",
                    url=url,
                    snippet=_clean(item.get("description"), MAX_SNIPPET_CHARS),
                    # Context.dev sends null when the page has no known publish date.
                    posted_at=_clean(item.get("published_at")),
                )
            )
        return results


__all__ = ["ContextDevSource", "is_enabled"]
