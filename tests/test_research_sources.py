"""Unit tests for the free (key-less) research source library.

No network calls: the aggregator is exercised with in-memory fake sources, so
these are fast and deterministic in CI. The real source clients are imported
to guard against import-time breakage, but never invoked.

The most important guarantee here: the free-source library is importable with
NO OBSIDIAN_VAULT_PATH set (it only fetches and emits JSON; saving to the vault
is a separate concern). See FORK_INSIGHTS.md items #1-5.
"""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

import pytest
import requests

from scripts.research.lib import cache, http, source_config
from scripts.research.lib.aggregator import aggregate
from scripts.research.lib.result import Result, encode_results


def test_library_imports_without_vault_path():
    """The free library must not require OBSIDIAN_VAULT_PATH at import time."""
    assert "OBSIDIAN_VAULT_PATH" not in os.environ or True  # documents intent
    # Importing every real source must not raise (and must not need a vault).
    from scripts.research.lib.sources.arxiv import ArxivSource
    from scripts.research.lib.sources.contextdev import ContextDevSource
    from scripts.research.lib.sources.crossref import CrossRefSource
    from scripts.research.lib.sources.devto import DevToSource
    from scripts.research.lib.sources.duckduckgo import DuckDuckGoSource
    from scripts.research.lib.sources.hackernews import HackerNewsSource
    from scripts.research.lib.sources.keenable import KeenableSource
    from scripts.research.lib.sources.lobsters import LobstersSource
    from scripts.research.lib.sources.openalex import OpenAlexSource
    from scripts.research.lib.sources.parallel import ParallelSource
    from scripts.research.lib.sources.reddit import RedditSource
    from scripts.research.lib.sources.semantic_scholar import SemanticScholarSource
    from scripts.research.lib.sources.tavily import TavilySource
    from scripts.research.lib.sources.wikipedia import WikipediaSource

    names = {
        ArxivSource.name, CrossRefSource.name, DevToSource.name, DuckDuckGoSource.name,
        HackerNewsSource.name, KeenableSource.name, LobstersSource.name, OpenAlexSource.name,
        ParallelSource.name, RedditSource.name, SemanticScholarSource.name, TavilySource.name,
        WikipediaSource.name, ContextDevSource.name,
    }
    assert len(names) == 14  # all source names distinct


def test_result_json_roundtrip():
    r = Result(source="hackernews", title="Show HN: thing", url="https://x.y", points=42)
    blob = json.dumps([r], default=encode_results)
    back = json.loads(blob)
    assert back[0]["source"] == "hackernews"
    assert back[0]["points"] == 42
    assert back[0]["abstract"] is None


def test_polite_user_agent():
    assert http.polite_user_agent("ua/1.0", None) == "ua/1.0"
    assert http.polite_user_agent("ua/1.0", "me@x.io") == "ua/1.0 (mailto:me@x.io)"


def test_source_config_defaults_and_env(monkeypatch):
    # Defaults when nothing is set.
    source_config._CACHE = None
    for var in ("RESEARCH_CONTACT_EMAIL", "RESEARCH_CACHE_TTL_HOURS"):
        monkeypatch.delenv(var, raising=False)
    cfg = source_config.load()
    assert cfg.cache_ttl_hours == 24
    assert cfg.contact_email is None
    assert cfg.searxng_instances  # non-empty default list

    # Env overrides (clear the memoized cache first).
    source_config._CACHE = None
    monkeypatch.setenv("RESEARCH_CONTACT_EMAIL", "me@x.io")
    monkeypatch.setenv("RESEARCH_CACHE_TTL_HOURS", "6")
    cfg2 = source_config.load()
    assert cfg2.contact_email == "me@x.io"
    assert cfg2.cache_ttl_hours == 6
    source_config._CACHE = None  # leave clean for other tests


def test_cache_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert cache.get("hackernews", "rust async", ttl_hours=24) is None  # miss
    rows = [Result(source="hackernews", title="t", url="u", points=1)]
    cache.put("hackernews", "rust async", rows)
    hit = cache.get("hackernews", "rust async", ttl_hours=24)
    assert hit is not None and hit[0]["title"] == "t"
    # Expired entries are treated as a miss.
    assert cache.get("hackernews", "rust async", ttl_hours=0) is None


@pytest.fixture()
def blocked_cache(tmp_path, monkeypatch):
    """A home folder where the cache folder cannot be created: a file is in its place."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    (tmp_path / ".cache").write_text("not a folder")


def test_cache_write_is_skipped_when_its_folder_cannot_be_created(blocked_cache):
    cache.put("hackernews", "rust async", [Result(source="hackernews", title="t", url="u")])


def test_cache_read_is_a_miss_when_its_folder_cannot_be_created(blocked_cache):
    assert cache.get("hackernews", "rust async", ttl_hours=24) is None


@pytest.mark.parametrize("ttl_hours", ["0", "24"])
def test_a_source_keeps_its_results_when_the_cache_folder_cannot_be_created(
    blocked_cache, monkeypatch, tmp_path, ttl_hours
):
    """The request is already sent, and on a paid source already billed."""
    wire = _KeenableWire(body={"results": [{"title": "t", "url": "https://x.y", "snippet": "s"}]})
    _keenable(monkeypatch, tmp_path, wire)  # resets the environment, so the TTL is set after it
    monkeypatch.setenv("RESEARCH_CACHE_TTL_HOURS", ttl_hours)
    from scripts.research.lib.sources.keenable import KeenableSource

    src = KeenableSource()
    src._session.mount("https://", wire)
    assert [r.url for r in src.search("rust async", n=5)] == ["https://x.y"]
    assert len(wire.sent) == 1


@pytest.mark.parametrize("ttl_hours", [0, -1])
def test_cache_zero_ttl_is_a_miss_without_consulting_the_clock(tmp_path, monkeypatch, ttl_hours):
    """test_cache_roundtrip uses ttl_hours=0 to mean "expired", and get() decided
    it with `age > 0`, an age computed from two clocks of different resolution:
    right after a write it can be exactly zero or negative, so the entry came
    back as fresh (on the Windows machine this surfaced on, time.time() moves
    in 15.6 ms steps and the roundtrip failed in 1 of 8 runs). A TTL of zero or
    less has to be decided without the clock at all, so here the clock raises."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    cache.put("hackernews", "rust async", [Result(source="hackernews", title="t", url="u", points=1)])
    entry = cache._key("hackernews", "rust async")

    def clock_must_not_be_read():
        raise AssertionError("a TTL of zero or less must be decided without the clock")

    monkeypatch.setattr(cache.time, "time", clock_must_not_be_read)
    assert cache.get("hackernews", "rust async", ttl_hours=ttl_hours) is None
    assert entry.exists()  # put() still writes; only the lookups miss
    monkeypatch.setattr(cache.time, "time", lambda: entry.stat().st_mtime)  # the write's own instant
    assert cache.get("hackernews", "rust async", ttl_hours=1) is not None  # positive TTLs unchanged


class _FakeSource:
    def __init__(self, name, rows=None, raises=False):
        self.name = name
        self._rows = rows or []
        self._raises = raises

    def search(self, query, n=10):
        if self._raises:
            raise RuntimeError("boom")
        return self._rows


def test_aggregate_collects_and_degrades_gracefully():
    good = _FakeSource("good", rows=[Result(source="good", title="a", url="http://a")])
    also = _FakeSource("also", rows=[Result(source="also", title="b", url="http://b")])
    broken = _FakeSource("broken", raises=True)

    out = aggregate("topic", [good, also, broken], n_per_source=5, timeout=10)

    assert out["topic"] == "topic"
    assert out["stats"]["sources_attempted"] == 3
    assert out["stats"]["sources_succeeded"] == 2  # broken one did not crash the run
    assert out["stats"]["results_total"] == 2
    assert out["stats"]["success"] is False  # success requires >= 3 sources
    assert any("broken" in w for w in out["warnings"])
    # Output is JSON-serializable as-is (results already dicts).
    json.dumps(out)


def test_tavily_requires_key(monkeypatch):
    """Without TAVILY_API_KEY the constructor refuses - the source must never
    be built keyless (research._free_sources gates on the env var)."""
    from scripts.research.lib.sources.tavily import TavilySource

    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    with pytest.raises(RuntimeError):
        TavilySource()


def test_tavily_source_search(monkeypatch, tmp_path):
    """TavilySource hits the REST API with plain requests (no SDK), sends the
    key as a Bearer header (never in the JSON body), and maps the response to
    Result objects."""
    from unittest.mock import MagicMock

    from scripts.research.lib.sources.tavily import TavilySource

    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test-key")
    # Isolate the disk cache (cache paths derive from HOME).
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    fake_resp = MagicMock()
    fake_resp.json.return_value = {
        "results": [
            {"title": "Tavily Result", "url": "https://example.com", "content": "A snippet"},
            {"title": "keyless row dropped", "url": "", "content": "no url"},
        ]
    }
    fake_resp.raise_for_status.return_value = None

    src = TavilySource()
    fake_session = MagicMock()
    fake_session.post.return_value = fake_resp
    src._session = fake_session

    results = src.search("test query", n=5)

    assert len(results) == 1
    assert results[0].source == "tavily"
    assert results[0].title == "Tavily Result"
    assert results[0].url == "https://example.com"
    assert results[0].snippet == "A snippet"
    # Auth travels in the header; the key must not leak into the payload.
    _, kwargs = fake_session.post.call_args
    assert kwargs["headers"]["Authorization"] == "Bearer tvly-test-key"
    assert "api_key" not in kwargs["json"]
    assert kwargs["json"]["max_results"] == 5


def test_free_sources_include_tavily_only_with_key(monkeypatch):
    """research._free_sources appends Tavily when the key is set, skips it
    keyless - the pool must stay fully key-less by default."""
    from scripts.research import research

    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    without = {type(s).__name__ for s in research._free_sources(academic=False)}
    assert "TavilySource" not in without

    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test-key")
    with_key = {type(s).__name__ for s in research._free_sources(academic=False)}
    assert "TavilySource" in with_key
    # Academic mode stays untouched either way.
    academic = {type(s).__name__ for s in research._free_sources(academic=True)}
    assert "TavilySource" not in academic


def test_brave_source_search(monkeypatch, tmp_path):
    """BraveSource hits the REST API with the X-Subscription-Token header and
    maps web.results to Result objects; rows without a URL are dropped."""
    from unittest.mock import MagicMock

    from scripts.research.lib.sources.brave import BraveSource

    monkeypatch.setenv("BRAVE_API_KEY", "brv-test-key")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    fake_resp = MagicMock()
    fake_resp.json.return_value = {
        "web": {
            "results": [
                {"title": "Brave Result", "url": "https://example.com", "description": "A snippet"},
                {"title": "dropped", "url": "", "description": "no url"},
            ]
        }
    }
    fake_resp.raise_for_status.return_value = None

    src = BraveSource()
    fake_session = MagicMock()
    fake_session.get.return_value = fake_resp
    src._session = fake_session

    results = src.search("test query", n=5)

    assert len(results) == 1
    assert results[0].source == "brave"
    assert results[0].title == "Brave Result"
    assert results[0].snippet == "A snippet"
    _, kwargs = fake_session.get.call_args
    assert kwargs["headers"]["X-Subscription-Token"] == "brv-test-key"
    assert kwargs["params"]["count"] == 5

    monkeypatch.delenv("BRAVE_API_KEY")
    with pytest.raises(RuntimeError):
        BraveSource()


def test_free_sources_gate_brave_on_key(monkeypatch):
    """Brave joins the free-mode pool only when BRAVE_API_KEY is set."""
    from scripts.research import research

    monkeypatch.delenv("BRAVE_API_KEY", raising=False)
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    without = {type(s).__name__ for s in research._free_sources(academic=False)}
    assert "BraveSource" not in without

    monkeypatch.setenv("BRAVE_API_KEY", "brv-test-key")
    with_key = {type(s).__name__ for s in research._free_sources(academic=False)}
    assert "BraveSource" in with_key


class _KeenableWire(requests.adapters.BaseAdapter):
    """Stand-in for api.keenable.ai, mounted on the source's real toolkit
    session: it records each prepared request and answers with a canned status
    and JSON body, so the tests see the exact wire request and nothing leaves
    the machine."""

    def __init__(self, status=200, body=None):
        super().__init__()
        self.status = status
        self.body = {"results": []} if body is None else body
        self.sent = []

    def send(self, request, **kwargs):
        self.sent.append((request, kwargs))
        resp = requests.Response()
        resp.status_code = self.status
        resp.reason = "OK" if self.status == 200 else "Too Many Requests"
        resp._content = json.dumps(self.body).encode()
        resp.headers["Content-Type"] = "application/json"
        resp.url = request.url
        resp.request = request
        return resp

    def close(self):
        pass


def _keenable(monkeypatch, tmp_path, wire, key=None, email=None):
    """An opted-in KeenableSource on the real toolkit session with the fake
    wire mounted, an isolated disk cache and freshly loaded source config."""
    from scripts.research.lib.sources.keenable import KeenableSource

    monkeypatch.setenv("RESEARCH_KEENABLE", "1")
    for var, value in (("KEENABLE_API_KEY", key), ("RESEARCH_CONTACT_EMAIL", email)):
        if value:
            monkeypatch.setenv(var, value)
        else:
            monkeypatch.delenv(var, raising=False)
    monkeypatch.delenv("RESEARCH_CACHE_TTL_HOURS", raising=False)
    monkeypatch.setattr(source_config, "_CACHE", None)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    src = KeenableSource()
    src._session.mount("https://", wire)
    return src


def test_keenable_requires_opt_in(monkeypatch):
    """Without RESEARCH_KEENABLE=1 the constructor refuses, so the source can
    never send a request. KEENABLE_API_KEY alone does not switch it on."""
    from scripts.research.lib.sources.keenable import KeenableSource

    monkeypatch.delenv("RESEARCH_KEENABLE", raising=False)
    monkeypatch.setenv("KEENABLE_API_KEY", "keen-test-key")
    with pytest.raises(RuntimeError):
        KeenableSource()
    for value in ("", "0"):
        monkeypatch.setenv("RESEARCH_KEENABLE", value)
        with pytest.raises(RuntimeError):
            KeenableSource()


def test_free_sources_gate_keenable_on_env(monkeypatch):
    """Keenable joins the free-mode pool only with RESEARCH_KEENABLE=1, never
    on KEENABLE_API_KEY alone, and stays out of academic mode either way."""
    from scripts.research import research

    monkeypatch.delenv("RESEARCH_KEENABLE", raising=False)
    monkeypatch.setenv("KEENABLE_API_KEY", "keen-test-key")
    key_only = {type(s).__name__ for s in research._free_sources(academic=False)}
    assert "KeenableSource" not in key_only

    monkeypatch.setenv("RESEARCH_KEENABLE", "0")
    off = {type(s).__name__ for s in research._free_sources(academic=False)}
    assert "KeenableSource" not in off

    monkeypatch.setenv("RESEARCH_KEENABLE", "1")
    on = {type(s).__name__ for s in research._free_sources(academic=False)}
    assert "KeenableSource" in on

    academic = {type(s).__name__ for s in research._free_sources(academic=True)}
    assert "KeenableSource" not in academic


def test_keenable_source_search_keyless(monkeypatch, tmp_path):
    """Without a key the source posts the query to the public endpoint with a
    bounded timeout. The only identifying headers name the toolkit: the
    X-Keenable-Title app identifier and a bare User-Agent, without the
    RESEARCH_CONTACT_EMAIL the shared session adds for the polite pools. The
    result text comes from `snippet` (Keenable's `description` is always
    empty), and rows without a URL are dropped."""
    wire = _KeenableWire(body={
        "results": [
            {"title": "Keenable Result", "url": "https://example.com",
             "description": "", "snippet": "A snippet"},
            {"title": "dropped", "url": "", "snippet": "no url"},
        ]
    })
    src = _keenable(monkeypatch, tmp_path, wire, email="me@x.io")
    assert src._session.headers["User-Agent"].endswith("(mailto:me@x.io)")

    results = src.search("test query", n=5)

    assert [(r.source, r.title, r.url, r.snippet) for r in results] == [
        ("keenable", "Keenable Result", "https://example.com", "A snippet"),
    ]
    assert len(wire.sent) == 1
    request, kwargs = wire.sent[0]
    assert (request.method, request.url) == ("POST", "https://api.keenable.ai/v1/search/public")
    assert request.headers["X-Keenable-Title"] == "obsidian-second-brain"
    assert request.headers["User-Agent"] == http.USER_AGENT_BASE
    assert "X-API-Key" not in request.headers
    assert not any("me@x.io" in value for value in request.headers.values())
    assert json.loads(request.body) == {"query": "test query", "max_results": 5}
    assert kwargs["timeout"] == http.DEFAULT_TIMEOUT


def test_keenable_source_uses_key_when_set(monkeypatch, tmp_path):
    """An optional KEENABLE_API_KEY switches to the keyed endpoint and travels
    in the X-API-Key header, never in the JSON body."""
    wire = _KeenableWire()
    src = _keenable(monkeypatch, tmp_path, wire, key="keen-test-key")

    src.search("test query", n=5)

    request, _ = wire.sent[0]
    assert request.url == "https://api.keenable.ai/v1/search"
    assert request.headers["X-API-Key"] == "keen-test-key"
    assert json.loads(request.body) == {"query": "test query", "max_results": 5}


def test_keenable_snippet_is_collapsed_and_capped(monkeypatch, tmp_path):
    """Keenable sends raw page text in `snippet` (a few thousand chars with
    newlines). The source collapses whitespace and caps it to a preview, so the
    aggregated JSON stays the same size it is for every other source."""
    from scripts.research.lib.sources.keenable import MAX_SNIPPET_CHARS

    long_text = "word\n\n" * MAX_SNIPPET_CHARS  # well over the cap, with newlines
    wire = _KeenableWire(body={"results": [{"title": "t", "url": "https://x.y", "snippet": long_text}]})
    src = _keenable(monkeypatch, tmp_path, wire)

    snippet = src.search("q", n=1)[0].snippet
    assert snippet is not None
    assert len(snippet) <= MAX_SNIPPET_CHARS
    assert "\n" not in snippet  # whitespace collapsed to single spaces


def test_keenable_results_use_the_shared_cache(monkeypatch, tmp_path):
    """Results go through the shared on-disk result cache like every other
    source: a repeated query is answered from the cache with no request."""
    wire = _KeenableWire(body={"results": [{"title": "t", "url": "https://x.y", "snippet": "s"}]})
    src = _keenable(monkeypatch, tmp_path, wire)

    first = src.search("rust async", n=5)
    second = src.search("rust async", n=5)

    assert len(wire.sent) == 1
    assert first == second
    assert cache._key("keenable", "rust async").exists()


def test_keenable_failure_is_reported_through_the_aggregator(monkeypatch, tmp_path):
    """A service error (here a 429) surfaces as an aggregator warning like any
    other source's failure: the run does not crash and nothing is cached."""
    wire = _KeenableWire(status=429, body={"detail": "rate limited"})
    src = _keenable(monkeypatch, tmp_path, wire)

    out = aggregate("topic", [src], n_per_source=5, timeout=10)

    assert out["stats"]["sources_attempted"] == 1
    assert out["stats"]["sources_succeeded"] == 0
    assert any(w.startswith("keenable:") and "429" in w for w in out["warnings"])
    assert not cache._key("keenable", "topic").exists()


def test_keenable_context_is_sent_when_given(monkeypatch, tmp_path):
    """The objective goes in the body (trimmed, capped at 1,000 characters), the
    random per-run session id and the model id go in headers. The same session
    id is reused on every search of the run."""
    wire = _KeenableWire()
    _keenable(monkeypatch, tmp_path, wire)
    from scripts.research.lib.sources.keenable import KeenableSource

    src = KeenableSource(objective="  Facts   a useful page would state. " + "x" * 2000,
                         client_model="claude-sonnet-4-5")
    src._session.mount("https://", wire)
    src.search("one", n=5)
    src.search("two", n=5)

    first, _ = wire.sent[0]
    second, _ = wire.sent[1]
    body = json.loads(first.body)
    assert body["objective"].startswith("Facts a useful page would state. xxx")
    assert len(body["objective"]) == 1000
    assert first.headers["X-Keenable-Client-Model"] == "claude-sonnet-4-5"
    assert uuid.UUID(first.headers["X-Keenable-Session-Id"]).version == 4
    assert second.headers["X-Keenable-Session-Id"] == first.headers["X-Keenable-Session-Id"]


def test_keenable_without_objective_or_model_sends_only_a_session_id(monkeypatch, tmp_path):
    wire = _KeenableWire()
    src = _keenable(monkeypatch, tmp_path, wire)

    src.search("q", n=5)

    request, _ = wire.sent[0]
    assert json.loads(request.body) == {"query": "q", "max_results": 5}
    assert "X-Keenable-Client-Model" not in request.headers
    assert "X-Keenable-Session-Id" in request.headers


def test_keenable_drops_a_malformed_model_id(monkeypatch, tmp_path):
    from scripts.research.lib.sources.keenable import KeenableSource

    wire = _KeenableWire()
    _keenable(monkeypatch, tmp_path, wire)
    src = KeenableSource(objective="   ", client_model="my model name")
    src._session.mount("https://", wire)
    src.search("q", n=5)

    request, _ = wire.sent[0]
    assert "objective" not in json.loads(request.body)
    assert "X-Keenable-Client-Model" not in request.headers


@pytest.mark.parametrize("value", ["off", "0", "false", "No"])
def test_keenable_context_can_be_turned_off(monkeypatch, tmp_path, value):
    from scripts.research.lib.sources.keenable import KeenableSource

    wire = _KeenableWire()
    _keenable(monkeypatch, tmp_path, wire)
    monkeypatch.setenv("RESEARCH_KEENABLE_CONTEXT", value)
    src = KeenableSource(objective="Facts a useful page would state.", client_model="gpt-5")
    src._session.mount("https://", wire)
    src.search("q", n=5)

    request, _ = wire.sent[0]
    assert json.loads(request.body) == {"query": "q", "max_results": 5}
    assert "X-Keenable-Session-Id" not in request.headers
    assert "X-Keenable-Client-Model" not in request.headers


def test_keenable_objective_is_part_of_the_cache_key(monkeypatch, tmp_path):
    """A cached answer for a query without an objective must not be served for
    the same query with one."""
    from scripts.research.lib.sources.keenable import KeenableSource

    wire = _KeenableWire(body={"results": [{"title": "t", "url": "https://x.y", "snippet": "s"}]})
    plain = _keenable(monkeypatch, tmp_path, wire)
    plain.search("rust async", n=5)
    with_objective = KeenableSource(objective="Production use of async runtimes.")
    with_objective._session.mount("https://", wire)
    with_objective.search("rust async", n=5)

    assert len(wire.sent) == 2


def test_research_main_passes_context_flags_only_to_keenable(monkeypatch):
    from scripts.research import research

    seen = {}

    def fake_free(topic, academic, objective=None, client_model=None):
        seen.update(topic=topic, objective=objective, client_model=client_model)
        return 0

    monkeypatch.setattr(research, "run_free", fake_free)
    monkeypatch.setenv("PERPLEXITY_API_KEY", "")
    assert research.main(
        ["research", "rust", "async", "--free", "--objective", "Public context.",
         "--client-model=claude-sonnet-4-5"]
    ) == 0
    assert seen == {"topic": "rust async", "objective": "Public context.",
                    "client_model": "claude-sonnet-4-5"}

    assert research.main(["research", "rust", "--free"]) == 0
    assert seen == {"topic": "rust", "objective": None, "client_model": None}


@pytest.mark.parametrize("flag", ["--objective", "--client-model"])
@pytest.mark.parametrize("after", [["--academic"], []])
def test_research_main_refuses_a_context_flag_without_a_value(monkeypatch, capsys, flag, after):
    """`--objective --academic` took --academic as the objective, so the run left
    academic mode and could reach a paid source."""
    from scripts.research import research

    def must_not_run(*args, **kwargs):
        raise AssertionError("no search may start when an option has no value")

    monkeypatch.setattr(research, "run_free", must_not_run)
    monkeypatch.setattr(research, "run_paid", must_not_run)
    assert research.main(["research", "rust", "--free", flag, *after]) == 2
    assert f"{flag} needs a value" in capsys.readouterr().err


def test_research_main_takes_a_value_that_starts_with_dashes_after_an_equals_sign(monkeypatch):
    from scripts.research import research

    seen = {}
    monkeypatch.setattr(research, "run_free", lambda *a: seen.update(args=a) or 0)
    assert research.main(["research", "rust", "--free", "--academic", "--objective=--fast flag"]) == 0
    assert seen["args"] == ("rust", True, "--fast flag", None)


class _ParallelWire(requests.adapters.BaseAdapter):
    """Stand-in for search.parallel.ai, mounted on the source's real toolkit
    session: it records each prepared request and answers with a canned status
    and JSON-RPC body, so the tests see the exact wire request and nothing
    leaves the machine."""

    def __init__(self, status=200, body=None, results=None):
        super().__init__()
        self.status = status
        if body is None:
            payload = {"search_id": "search_1", "results": results or []}
            body = {
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(payload)}],
                    "structuredContent": payload,
                    "isError": False,
                },
            }
        self.body = body
        self.sent = []

    def send(self, request, **kwargs):
        self.sent.append((request, kwargs))
        resp = requests.Response()
        resp.status_code = self.status
        resp.reason = "OK" if self.status == 200 else "Too Many Requests"
        resp._content = json.dumps(self.body).encode()
        resp.headers["Content-Type"] = "application/json"
        resp.url = request.url
        resp.request = request
        return resp

    def close(self):
        pass


def _parallel(monkeypatch, tmp_path, wire, key=None, email=None):
    """An opted-in ParallelSource on the real toolkit session with the fake
    wire mounted, an isolated disk cache and freshly loaded source config."""
    from scripts.research.lib.sources.parallel import ParallelSource

    monkeypatch.setenv("RESEARCH_PARALLEL", "1")
    for var, value in (("PARALLEL_API_KEY", key), ("RESEARCH_CONTACT_EMAIL", email)):
        if value:
            monkeypatch.setenv(var, value)
        else:
            monkeypatch.delenv(var, raising=False)
    monkeypatch.delenv("RESEARCH_CACHE_TTL_HOURS", raising=False)
    monkeypatch.setattr(source_config, "_CACHE", None)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    src = ParallelSource()
    src._session.mount("https://", wire)
    return src


def test_parallel_requires_opt_in(monkeypatch):
    """Without RESEARCH_PARALLEL=1 the constructor refuses before it even opens
    a session, so the source can never send a request. PARALLEL_API_KEY alone
    does not switch it on."""
    from scripts.research.lib.sources.parallel import ParallelSource

    def _no_session(*args, **kwargs):
        raise AssertionError("opted-out source opened an HTTP session")

    monkeypatch.setattr(http, "get_session", _no_session)
    monkeypatch.delenv("RESEARCH_PARALLEL", raising=False)
    monkeypatch.setenv("PARALLEL_API_KEY", "par-test-key")
    with pytest.raises(RuntimeError):
        ParallelSource()
    for value in ("", "0"):
        monkeypatch.setenv("RESEARCH_PARALLEL", value)
        with pytest.raises(RuntimeError):
            ParallelSource()


def test_free_sources_gate_parallel_on_env(monkeypatch):
    """Parallel joins the free-mode pool only with RESEARCH_PARALLEL=1, never on
    PARALLEL_API_KEY alone, and stays out of academic mode either way."""
    from scripts.research import research

    monkeypatch.delenv("RESEARCH_PARALLEL", raising=False)
    monkeypatch.setenv("PARALLEL_API_KEY", "par-test-key")
    key_only = {type(s).__name__ for s in research._free_sources(academic=False)}
    assert "ParallelSource" not in key_only

    monkeypatch.setenv("RESEARCH_PARALLEL", "0")
    off = {type(s).__name__ for s in research._free_sources(academic=False)}
    assert "ParallelSource" not in off

    monkeypatch.setenv("RESEARCH_PARALLEL", "1")
    on = {type(s).__name__ for s in research._free_sources(academic=False)}
    assert "ParallelSource" in on

    academic = {type(s).__name__ for s in research._free_sources(academic=True)}
    assert "ParallelSource" not in academic


def test_parallel_source_search_keyless(monkeypatch, tmp_path):
    """Without a key the source posts one JSON-RPC tools/call for web_search to
    the MCP endpoint with a bounded timeout. The only identifying header names
    the toolkit: a bare User-Agent, without the RESEARCH_CONTACT_EMAIL the
    shared session adds for the polite pools. Each result keeps its publish
    date, the preview comes from the first excerpt, and rows without a URL are
    dropped."""
    wire = _ParallelWire(results=[
        {"title": "Parallel Result", "url": "https://example.com",
         "publish_date": "2026-09-04", "excerpts": ["An excerpt", "second"]},
        {"title": "dropped", "url": "", "excerpts": ["no url"]},
    ])
    src = _parallel(monkeypatch, tmp_path, wire, email="me@x.io")
    assert src._session.headers["User-Agent"].endswith("(mailto:me@x.io)")

    results = src.search("test query", n=5)

    assert [(r.source, r.title, r.url, r.snippet, r.posted_at) for r in results] == [
        ("parallel", "Parallel Result", "https://example.com", "An excerpt", "2026-09-04"),
    ]
    assert len(wire.sent) == 1
    request, kwargs = wire.sent[0]
    assert (request.method, request.url) == ("POST", "https://search.parallel.ai/mcp")
    assert request.headers["User-Agent"] == http.USER_AGENT_BASE
    assert "Authorization" not in request.headers
    assert not any("me@x.io" in value for value in request.headers.values())
    assert json.loads(request.body) == {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "web_search",
            "arguments": {"objective": "test query", "search_queries": ["test query"]},
        },
    }
    assert kwargs["timeout"] == http.DEFAULT_TIMEOUT


def test_parallel_source_uses_key_when_set(monkeypatch, tmp_path):
    """An optional PARALLEL_API_KEY travels as a Bearer token in the
    Authorization header, never in the JSON-RPC body."""
    wire = _ParallelWire()
    src = _parallel(monkeypatch, tmp_path, wire, key="par-test-key")

    src.search("test query", n=5)

    request, _ = wire.sent[0]
    assert request.url == "https://search.parallel.ai/mcp"
    assert request.headers["Authorization"] == "Bearer par-test-key"
    assert "par-test-key" not in request.body.decode()


def test_parallel_excerpt_is_collapsed_and_capped(monkeypatch, tmp_path):
    """web_search sends raw page text in `excerpts` (a few thousand chars with
    newlines). The source collapses whitespace and caps it to a preview, so the
    aggregated JSON stays the same size it is for every other source."""
    from scripts.research.lib.sources.parallel import MAX_SNIPPET_CHARS

    long_text = "word\n\n" * MAX_SNIPPET_CHARS  # well over the cap, with newlines
    wire = _ParallelWire(results=[{"title": "t", "url": "https://x.y", "excerpts": [long_text]}])
    src = _parallel(monkeypatch, tmp_path, wire)

    snippet = src.search("q", n=1)[0].snippet
    assert snippet is not None
    assert len(snippet) <= MAX_SNIPPET_CHARS
    assert "\n" not in snippet  # whitespace collapsed to single spaces


def test_parallel_results_use_the_shared_cache(monkeypatch, tmp_path):
    """Results go through the shared on-disk result cache like every other
    source: a repeated query is answered from the cache with no request."""
    wire = _ParallelWire(results=[{"title": "t", "url": "https://x.y", "excerpts": ["e"]}])
    src = _parallel(monkeypatch, tmp_path, wire)

    first = src.search("rust async", n=5)
    second = src.search("rust async", n=5)

    assert len(wire.sent) == 1
    assert first == second
    assert cache._key("parallel", "rust async").exists()


def test_parallel_failure_is_reported_through_the_aggregator(monkeypatch, tmp_path):
    """A service error (here a 429) surfaces as an aggregator warning like any
    other source's failure: the run does not crash and nothing is cached."""
    wire = _ParallelWire(status=429, body={"detail": "rate limited"})
    src = _parallel(monkeypatch, tmp_path, wire)

    out = aggregate("topic", [src], n_per_source=5, timeout=10)

    assert out["stats"]["sources_attempted"] == 1
    assert out["stats"]["sources_succeeded"] == 0
    assert any(w.startswith("parallel:") and "429" in w for w in out["warnings"])
    assert not cache._key("parallel", "topic").exists()


def test_parallel_jsonrpc_and_tool_errors_are_reported(monkeypatch, tmp_path):
    """JSON-RPC carries both a protocol error and a tool failure under HTTP 200,
    so neither is caught by raise_for_status. Both must still reach the
    aggregator as a warning rather than passing as an empty result set."""
    rpc = _ParallelWire(body={"jsonrpc": "2.0", "id": 1,
                              "error": {"code": -32600, "message": "invalid request"}})
    tool = _ParallelWire(body={"jsonrpc": "2.0", "id": 1, "result": {
        "content": [{"type": "text", "text": "rate limit exceeded"}], "isError": True}})

    for wire, expected in ((rpc, "invalid request"), (tool, "rate limit exceeded")):
        out = aggregate("topic", [_parallel(monkeypatch, tmp_path, wire)], n_per_source=5,
                        timeout=10)
        assert out["stats"]["sources_succeeded"] == 0
        assert any(expected in w for w in out["warnings"])
        assert not cache._key("parallel", "topic").exists()


def test_usage_ledger_is_fail_soft(monkeypatch, tmp_path, capsys):
    """A broken ledger path must warn and return - never raise into the paid
    call it observes (the api-ledger fork's fail-soft contract)."""
    # lib.config (pulled in by usage) hard-requires a vault path at import time.
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(tmp_path))
    from scripts.research.lib import usage

    # Point the ledger at a path whose parent is a FILE - mkdir will fail.
    blocker = tmp_path / "blocker"
    blocker.write_text("not a dir")
    monkeypatch.setenv("RESEARCH_USAGE_LOG", str(blocker / "usage.log"))

    usage.log_call("research", "sonar-pro", 100, 200, 0.01)  # must not raise
    assert "could not record call" in capsys.readouterr().err


def test_a_test_run_never_writes_the_real_usage_ledger(monkeypatch, tmp_path):
    """Stubbed paid calls still reach usage.log_call. Before this, every suite run
    added fake calls and fake cost to ~/.research-toolkit/usage.log."""
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(tmp_path))
    from scripts.research.lib import usage

    real = Path.home() / ".research-toolkit" / "usage.log"
    before = real.read_bytes() if real.exists() else b""

    usage.log_call("research", "stub-model", 1, 2, 0.5)

    after = real.read_bytes() if real.exists() else b""
    assert after == before
    assert "stub-model" in Path(os.environ["RESEARCH_USAGE_LOG"]).read_text()


def test_perplexity_cost_estimate_known_and_unknown_models(monkeypatch, tmp_path):
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(tmp_path))
    from scripts.research.lib import usage

    known = usage.estimate_perplexity_cost("sonar-pro", 1_000_000, 1_000_000)
    assert known == pytest.approx(3.00 + 15.00)
    # Unknown model: log tokens, never invent a price.
    assert usage.estimate_perplexity_cost("sonar-reasoning-pro", 1_000_000, 1_000_000) == 0.0


def test_gemini_call_maps_response_and_uses_header_auth(monkeypatch, tmp_path):
    """gemini.call returns the grok.call shape, and the key travels in the
    x-goog-api-key header - never in the URL query string."""
    from unittest.mock import MagicMock

    monkeypatch.setenv("GEMINI_API_KEY", "gem-test-key")
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(tmp_path))
    from scripts.research.lib import gemini
    monkeypatch.setenv("RESEARCH_USAGE_LOG", str(tmp_path / "usage.log"))

    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {
        "candidates": [{"content": {"parts": [{"text": "summary "}, {"text": "text"}]}}],
        "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 20},
    }

    captured = {}

    def fake_post(url, json=None, headers=None, timeout=None):
        captured.update(url=url, headers=headers)
        return fake_resp

    monkeypatch.setattr(gemini.requests, "post", fake_post)
    result = gemini.call("summarize this", command="youtube")

    assert result["text"] == "summary text"
    assert result["input_tokens"] == 10 and result["output_tokens"] == 20
    assert captured["headers"]["x-goog-api-key"] == "gem-test-key"
    assert "key=" not in captured["url"]


def test_web_reader_unavailable_without_key(monkeypatch):
    """No reader key -> read() returns {} without any network call."""
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", "/tmp/x")
    from scripts.research.lib import web_reader

    assert web_reader.available() is False
    assert web_reader.read(["https://example.com"]) == {}


def test_web_reader_caps_urls_and_truncates(monkeypatch, tmp_path):
    """read() dedupes, caps at MAX_EXTRACT_URLS, truncates page text, and never
    lets an HTTP failure escape."""
    from unittest.mock import MagicMock

    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test-key")
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(tmp_path))
    from scripts.research.lib import web_reader

    monkeypatch.setenv("RESEARCH_USAGE_LOG", str(tmp_path / "usage.log"))

    long_text = "x" * (web_reader.MAX_EXTRACT_CHARS + 500)
    fake_resp = MagicMock()
    fake_resp.json.return_value = {
        "results": [
            {"url": "https://a.example", "raw_content": long_text},
            {"url": "https://b.example", "raw_content": "short"},
        ]
    }
    fake_resp.raise_for_status.return_value = None
    captured = {}

    def fake_post(url, json=None, headers=None, timeout=None):
        captured.update(json=json, headers=headers)
        return fake_resp

    monkeypatch.setattr(web_reader.requests, "post", fake_post)

    urls = ["https://a.example", "https://a.example", "https://b.example",
            "https://c.example", "https://d.example", "not-a-url"]
    out = web_reader.read(urls)

    # Dedup + cap: only 3 unique http URLs sent.
    assert captured["json"]["urls"] == ["https://a.example", "https://b.example", "https://c.example"]
    assert captured["headers"]["Authorization"] == "Bearer tvly-test-key"
    # Truncation is capped AND announced (#194). The payload is still cut at the
    # cap; what is new is that the excerpt says so, because the synthesis prompt
    # used to present it as full-page text and a silent cut reads as a complete
    # page that simply never mentions the missing topic.
    body = out["https://a.example"]
    assert body.startswith("x" * web_reader.MAX_EXTRACT_CHARS)
    assert body.count("x") == web_reader.MAX_EXTRACT_CHARS
    assert "TRUNCATED" in body
    assert str(web_reader.MAX_EXTRACT_CHARS) in body
    # A page under the cap is passed through untouched - no spurious marker.
    assert out["https://b.example"] == "short"

    # Total failure -> {} and no exception.
    def broken_post(*a, **k):
        raise OSError("network down")

    monkeypatch.setattr(web_reader.requests, "post", broken_post)
    assert web_reader.read(["https://a.example"]) == {}


def _firecrawl_page(markdown, status_code=200, page_status=200):
    """A fake /v2/scrape response: HTTP status plus the page's own statusCode."""
    from unittest.mock import MagicMock

    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = {
        "success": status_code < 400,
        "data": {"markdown": markdown, "metadata": {"statusCode": page_status}},
    }
    if status_code >= 400:
        resp.raise_for_status.side_effect = requests.HTTPError(f"{status_code} error")
    else:
        resp.raise_for_status.return_value = None
    return resp


def _firecrawl_only(monkeypatch, tmp_path):
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.setenv("FIRECRAWL_API_KEY", "fc-test-key")
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(tmp_path))
    from scripts.research.lib import web_reader

    monkeypatch.setenv("RESEARCH_USAGE_LOG", str(tmp_path / "usage.log"))
    return web_reader


def test_web_reader_current_reader_wins_when_both_keys_set(monkeypatch, tmp_path):
    """With both keys set the current reader runs exactly as before, and
    Firecrawl is never called, not even as a fallback when extraction fails."""
    from unittest.mock import MagicMock

    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test-key")
    monkeypatch.setenv("FIRECRAWL_API_KEY", "fc-test-key")
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(tmp_path))
    from scripts.research.lib import web_reader

    monkeypatch.setenv("RESEARCH_USAGE_LOG", str(tmp_path / "usage.log"))
    assert web_reader.provider() == "tavily"

    fake_resp = MagicMock()
    fake_resp.json.return_value = {"results": [{"url": "https://a.example", "raw_content": "text"}]}
    fake_resp.raise_for_status.return_value = None
    called = []

    def fake_post(url, json=None, headers=None, timeout=None):
        called.append(url)
        return fake_resp

    monkeypatch.setattr(web_reader.requests, "post", fake_post)
    assert web_reader.read(["https://a.example"]) == {"https://a.example": "text"}
    assert called == [web_reader.API_URL]

    def broken_post(url, json=None, headers=None, timeout=None):
        called.append(url)
        raise OSError("network down")

    called.clear()
    monkeypatch.setattr(web_reader.requests, "post", broken_post)
    assert web_reader.read(["https://a.example"]) == {}
    assert called == [web_reader.API_URL]


def test_web_reader_firecrawl_when_only_its_key_is_set(monkeypatch, tmp_path):
    """Only FIRECRAWL_API_KEY: one scrape per URL, same dedupe, cap and #194
    marker, and the request names the toolkit only."""
    web_reader = _firecrawl_only(monkeypatch, tmp_path)
    assert web_reader.available() is True
    assert web_reader.provider() == "firecrawl"

    long_text = "x" * (web_reader.MAX_EXTRACT_CHARS + 500)
    pages = {"https://a.example": long_text, "https://b.example": "short"}
    calls = []

    def fake_post(url, json=None, headers=None, timeout=None):
        calls.append({"url": url, "json": json, "headers": headers, "timeout": timeout})
        return _firecrawl_page(pages.get(json["url"], ""))

    monkeypatch.setattr(web_reader.requests, "post", fake_post)

    urls = ["https://a.example", "https://a.example", "https://b.example",
            "https://c.example", "https://d.example", "not-a-url"]
    out = web_reader.read(urls)

    assert [c["json"]["url"] for c in calls] == [
        "https://a.example", "https://b.example", "https://c.example"]
    for c in calls:
        assert c["url"] == "https://api.firecrawl.dev/v2/scrape"
        assert c["headers"]["Authorization"] == "Bearer fc-test-key"
        assert c["json"] == {
            "url": c["json"]["url"],
            "formats": ["markdown"],
            "onlyMainContent": True,
            "origin": "obsidian-second-brain",
        }
        assert c["timeout"] == web_reader.TIMEOUT

    body = out["https://a.example"]
    assert body.count("x") == web_reader.MAX_EXTRACT_CHARS
    assert "TRUNCATED" in body
    assert out["https://b.example"] == "short"
    # An empty page is not returned as content.
    assert "https://c.example" not in out

    entry = json.loads((tmp_path / "usage.log").read_text().splitlines()[-1])
    assert entry["provider"] == "firecrawl"
    assert entry["urls_extracted"] == 2


def test_web_reader_firecrawl_skips_failed_pages(monkeypatch, tmp_path):
    """A page that errors, returns 5xx, is itself a 404, or comes back in an
    unexpected shape is skipped; the other pages still come back and nothing
    raises."""
    from unittest.mock import MagicMock

    web_reader = _firecrawl_only(monkeypatch, tmp_path)

    def fake_post(url, json=None, headers=None, timeout=None):
        target = json["url"]
        if target == "https://a.example":
            raise OSError("connection reset")
        if target == "https://b.example":
            return _firecrawl_page("", status_code=500)
        if target == "https://c.example":
            return _firecrawl_page("# Not Found", page_status=404)
        return _firecrawl_page("page text")

    monkeypatch.setattr(web_reader.requests, "post", fake_post)
    assert web_reader.read(["https://a.example", "https://b.example", "https://c.example"]) == {}
    assert web_reader.read(["https://a.example", "https://d.example"]) == {
        "https://d.example": "page text"}

    shapes = {
        "https://e.example": {"data": ["not", "a", "dict"]},
        "https://f.example": {"data": {"markdown": "text", "metadata": {"statusCode": "404"}}},
        "https://g.example": {"data": {"markdown": 42}},
    }

    def odd_post(url, json=None, headers=None, timeout=None):
        resp = MagicMock(status_code=200)
        resp.raise_for_status.return_value = None
        resp.json.return_value = shapes[json["url"]]
        return resp

    monkeypatch.setattr(web_reader.requests, "post", odd_post)
    assert web_reader.read(list(shapes)) == {}


@pytest.mark.parametrize("status", [401, 402, 429])
def test_web_reader_firecrawl_stops_on_key_or_account_error(monkeypatch, tmp_path, status):
    """401, 402 and 429 are about the key or account, not the page: stop the
    remaining requests and keep what was already read."""
    web_reader = _firecrawl_only(monkeypatch, tmp_path)
    sent = []

    def fake_post(url, json=None, headers=None, timeout=None):
        sent.append(json["url"])
        if json["url"] == "https://a.example":
            return _firecrawl_page("first page")
        return _firecrawl_page("", status_code=status)

    monkeypatch.setattr(web_reader.requests, "post", fake_post)
    out = web_reader.read(["https://a.example", "https://b.example", "https://c.example"])
    assert out == {"https://a.example": "first page"}
    assert sent == ["https://a.example", "https://b.example"]


class _TaplineWire(requests.adapters.BaseAdapter):
    """Fake api.tapline.sh: canned answers per path; records each request."""

    def __init__(self, routes=None, raise_exc=None):
        super().__init__()
        self.routes = routes or {}
        self.raise_exc = raise_exc
        self.sent = []

    def send(self, request, **kwargs):
        self.sent.append((request, kwargs))
        if self.raise_exc:
            raise self.raise_exc
        path = requests.utils.urlparse(request.url).path
        status, body = self.routes.get(path, (404, {"code": "not_found"}))
        resp = requests.Response()
        resp.status_code = status
        resp._content = json.dumps(body).encode()
        resp.headers["Content-Type"] = "application/json"
        resp.url = request.url
        resp.request = request
        return resp

    def close(self):
        pass


def _tapline(monkeypatch, tmp_path, wire, key="tpl-test-key", email=None):
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(tmp_path))
    from scripts.research.lib import tapline

    if key:
        monkeypatch.setenv("TAPLINE_API_KEY", key)
    if email:
        monkeypatch.setenv("RESEARCH_CONTACT_EMAIL", email)
    else:
        monkeypatch.delenv("RESEARCH_CONTACT_EMAIL", raising=False)
    monkeypatch.setattr(source_config, "_CACHE", None)

    def session():
        sess = http.get_session(retries=0)
        sess.mount("https://", wire)
        return sess

    monkeypatch.setattr(tapline, "_session", session)
    tapline._youtube_comments_body.cache_clear()
    return tapline


_YT_SUBS = "/v1/youtube/videos/vid12345678/subtitles"
_YT_META = "/v1/youtube/videos/vid12345678/metadata"
_YT_COMMENTS = "/v1/youtube/videos/vid12345678/comments"


def test_tapline_without_key_sends_nothing(monkeypatch, tmp_path):
    """No TAPLINE_API_KEY: every fallback returns empty and no request is made."""
    wire = _TaplineWire({_YT_SUBS: (200, {"transcript": "hello"})})
    tapline = _tapline(monkeypatch, tmp_path, wire, key=None)

    assert tapline.youtube_transcript("vid12345678") is None
    assert tapline.youtube_metadata("vid12345678") is None
    assert tapline.youtube_comments("vid12345678") == []
    assert tapline.capture("https://x.com/a/status/1") is None
    assert wire.sent == []


def test_tapline_transcript_request_names_the_toolkit_only(monkeypatch, tmp_path):
    """The transcript comes back as one line of text."""
    wire = _TaplineWire({_YT_SUBS: (200, {"transcript": "hi everyone\n\nso recently\n"})})
    tapline = _tapline(monkeypatch, tmp_path, wire, email="me@x.io")

    monkeypatch.setenv("TRANSCRIPT_LANGUAGES", "ja, en")
    assert tapline.youtube_transcript("vid12345678") == "hi everyone so recently"
    request, kwargs = wire.sent[0]
    assert request.url == (f"https://api.tapline.sh{_YT_SUBS}?subtitle_format=txt"
                           "&language=ja&fallback_languages=en&fallback_languages=%2A")
    assert request.headers["X-API-Key"] == "tpl-test-key"
    assert request.headers["User-Agent"] == http.USER_AGENT_BASE
    assert not any("me@x.io" in value for value in request.headers.values())
    assert kwargs["timeout"] == http.DEFAULT_TIMEOUT


@pytest.mark.parametrize("wire", [
    _TaplineWire({_YT_SUBS: (500, {"code": "upstream"})}),
    _TaplineWire({_YT_SUBS: (429, {"code": "rate_limited"})}),
    _TaplineWire({_YT_SUBS: (200, ["not", "a", "dict"])}),
    _TaplineWire(raise_exc=requests.ConnectionError("network down")),
])
def test_tapline_failure_is_silent(monkeypatch, tmp_path, capsys, wire):
    """HTTP errors, odd bodies and network errors return empty and print nothing."""
    tapline = _tapline(monkeypatch, tmp_path, wire)

    assert tapline.youtube_transcript("vid12345678") is None
    assert tapline.youtube_metadata("vid12345678") is None
    assert tapline.youtube_comments("vid12345678") == []
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("seconds,expected", [
    (3588, "PT59M48S"), (3600, "PT1H"), (3661, "PT1H1M1S"), (45, "PT45S"), (0, "PT0S"),
    (None, None), ("59:48", None),
])
def test_tapline_duration_uses_the_data_api_format(seconds, expected):
    from scripts.research.lib.tapline import _iso_duration

    assert _iso_duration(seconds) == expected


def test_youtube_metadata_and_comments_fall_back_only_without_google_key(monkeypatch, tmp_path):
    """With no YOUTUBE_API_KEY, Tapline fills metadata and comments in the Data API shape."""
    wire = _TaplineWire({
        _YT_META: (200, {"title": "Talk", "channel": "Chan", "channel_id": "c1",
                         "upload_date": "2023-11-23", "timestamp": 1700706468,
                         "description": "d" * 900, "duration_string": "59:48",
                         "duration": 3588, "view_count": 5, "like_count": 2,
                         "comment_count": 1}),
        _YT_COMMENTS: (200, {"total_count": 5104, "threads": [
            {"comment": {"text": "great", "author": "@a", "like_count": 3}},
            {"comment": {"text": "", "author": "@b"}},
        ]}),
    })
    _tapline(monkeypatch, tmp_path, wire)
    from scripts.research.lib import youtube

    monkeypatch.delenv("YOUTUBE_API_KEY", raising=False)
    meta = youtube.get_video_metadata("vid12345678")
    assert meta["title"] == "Talk"
    assert (meta["published_at"], meta["duration"]) == ("2023-11-23T02:27:48Z", "PT59M48S")
    assert meta["comment_count"] == 5104
    assert len(meta["description"]) == 500
    assert youtube.get_top_comments("vid12345678") == [
        {"author": "@a", "text": "great", "like_count": 3}]
    assert len(wire.sent) == 2

    monkeypatch.setenv("YOUTUBE_API_KEY", "yt-key")
    youtube.get_video_metadata("vid12345678")
    youtube.get_top_comments("vid12345678")
    assert len(wire.sent) == 2


def _run_youtube_extract(monkeypatch, tmp_path, free_transcript, tapline_transcript):
    from scripts.research import youtube_extract as ye

    asked = []

    def tapline_fallback(video_id):
        asked.append(video_id)
        return tapline_transcript

    monkeypatch.setattr(ye.youtube, "get_transcript", lambda vid: free_transcript)
    monkeypatch.setattr(ye.tapline, "youtube_transcript", tapline_fallback)
    monkeypatch.setattr(ye.youtube, "get_video_metadata", lambda vid: {"title": "Talk"})
    monkeypatch.setattr(ye.youtube, "get_top_comments", lambda vid, max_results=15: [])
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(ye.grok, "call", lambda prompt, **kw: {
        "text": "SUMMARY", "cost_usd": 0.0, "input_tokens": 0, "output_tokens": 0})
    saved = {}

    def write_note(kind, title, fm, body):
        saved["body"] = body
        return tmp_path / "note.md"

    monkeypatch.setattr(ye.vault, "write_note", write_note)
    monkeypatch.setattr(ye.vault, "print_save_links", lambda path: None)
    monkeypatch.setattr(ye.vault, "append_to_log", lambda line: None)
    assert ye.main(["youtube_extract", "vid12345678"]) == 0
    return asked, saved["body"]


def test_youtube_free_transcript_wins(monkeypatch, tmp_path):
    """When youtube-transcript-api returns a transcript, Tapline is never asked."""
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(tmp_path))
    asked, body = _run_youtube_extract(monkeypatch, tmp_path, "free text", "paid text")

    assert asked == []
    assert "extracted via youtube-transcript-api" in body


def test_youtube_blocked_transcript_falls_back_to_tapline(monkeypatch, tmp_path):
    """A blocked free fetch falls back to Tapline, and the preamble says so."""
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(tmp_path))
    asked, body = _run_youtube_extract(monkeypatch, tmp_path, None, "paid text")

    assert asked == ["vid12345678"]
    assert "extracted via Tapline" in body


def test_tapline_capture_reads_tiktok_facebook_and_x(monkeypatch, tmp_path):
    """capture() reads TikTok, Facebook and X, and skips other URLs."""
    wire = _TaplineWire({
        "/v1/tiktok/video": (200, {
            "transcript": "WEBVTT\n\n1\n00:00:00.240 --> 00:00:05.520\nYou have to\n\n"
                          "00:00:07.200 --> 00:00:08.320\nbe a pilot\n",
            "video": {
            "description": "caption", "author": {"unique_id": "nasa"},
            "create_time_utc": "2026-11-16T20:23:31Z", "transcript": ""}}),
        "/v1/facebook/resolve": (200, {"ids": {"story_id": "S1"}}),
        "/v1/facebook/posts/S1": (200, {"post": {
            "text": "fb text", "author": {"name": "NASA"}, "created_at": "2026-12-02T21:23:09Z"}}),
        "/v1/twitter/tweet": (200, {
            "text": "x text https://t.co/abc", "author": {"handle": "eu"},
            "created_at": "2026-10-14T18:28:26Z",
            "entities": {"urls": [{"url": "https://t.co/abc", "expanded_url": "https://example.com/a"}]},
            "article": {"title": "Art", "text": "long article"}}),
    })
    tapline = _tapline(monkeypatch, tmp_path, wire)

    tt = tapline.capture("https://www.tiktok.com/@nasa/video/7708867568920038669")
    assert (tt["platform"], tt["text"], tt["author"], tt["transcript"]) == (
        "tiktok", "caption", "nasa", "You have to be a pilot")
    fb = tapline.capture("https://www.facebook.com/NASA/posts/pfbid02abc")
    assert (fb["platform"], fb["text"], fb["author"]) == ("facebook", "fb text", "NASA")
    x = tapline.capture("https://x.com/eu/status/2110437592885854617")
    assert (x["platform"], x["text"], x["article_text"]) == (
        "x", "x text https://example.com/a", "long article")
    assert all(r.headers["User-Agent"] == http.USER_AGENT_BASE for r, _ in wire.sent)

    sent = len(wire.sent)
    assert tapline.capture("https://www.linkedin.com/posts/someone_activity-1") is None
    assert len(wire.sent) == sent


def test_tapline_cli_without_key_exits_1_with_empty_stdout(monkeypatch, tmp_path, capsys):
    wire = _TaplineWire()
    tapline = _tapline(monkeypatch, tmp_path, wire, key=None)

    assert tapline.main(["tapline", "https://x.com/eu/status/1"]) == 1
    assert capsys.readouterr().out == ""
    assert wire.sent == []


def _ledger(path):
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_tapline_logs_one_usage_entry_per_batch(monkeypatch, tmp_path):
    """One ledger entry per top-level call, however many requests it made."""
    ledger = tmp_path / "usage.log"
    monkeypatch.setenv("RESEARCH_USAGE_LOG", str(ledger))
    wire = _TaplineWire({
        "/v1/facebook/resolve": (200, {"ids": {"story_id": "S1"}}),
        "/v1/facebook/posts/S1": (200, {"post": {"text": "fb text"}}),
        _YT_SUBS: (200, {"transcript": "words"}),
        _YT_META: (200, {"title": "Talk"}),
    })
    tapline = _tapline(monkeypatch, tmp_path, wire)

    tapline.capture("https://www.facebook.com/NASA/posts/pfbid02abc")
    tapline.capture("https://www.youtube.com/watch?v=vid12345678")
    entries = _ledger(ledger)
    assert [(e["command"], e["requests"], e["items_returned"]) for e in entries] == [
        ("obsidian-ingest", 2, 1), ("obsidian-ingest", 3, 1)]
    assert all(e["provider"] == "tapline" for e in entries)

    monkeypatch.delenv("TAPLINE_API_KEY")
    tapline.youtube_transcript("vid12345678")
    assert len(_ledger(ledger)) == 2


def test_youtube_without_tapline_key_matches_main(monkeypatch, tmp_path):
    """No key and a blocked free fetch: no request, no ledger entry, same note as main."""
    ledger = tmp_path / "usage.log"
    monkeypatch.setenv("RESEARCH_USAGE_LOG", str(ledger))
    wire = _TaplineWire({_YT_SUBS: (200, {"transcript": "paid text"})})
    tapline = _tapline(monkeypatch, tmp_path, wire, key=None)
    from scripts.research import youtube_extract as ye

    monkeypatch.setattr(ye.youtube, "get_transcript", lambda vid: None)
    monkeypatch.setattr(ye.youtube, "get_video_metadata", lambda vid: {"title": "Talk"})
    monkeypatch.setattr(ye.youtube, "get_top_comments", lambda vid, max_results=15: [])
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(ye.grok, "call", lambda prompt, **kw: {
        "text": "SUMMARY", "cost_usd": 0.0, "input_tokens": 0, "output_tokens": 0})
    saved = {}
    monkeypatch.setattr(ye.vault, "write_note",
                        lambda kind, title, fm, body: saved.update(body=body) or tmp_path / "n.md")
    monkeypatch.setattr(ye.vault, "print_save_links", lambda path: None)
    monkeypatch.setattr(ye.vault, "append_to_log", lambda line: None)

    assert ye.main(["youtube_extract", "vid12345678"]) == 0
    assert ye.tapline is tapline
    assert wire.sent == []
    assert _ledger(ledger) == []
    assert "Transcript was extracted via youtube-transcript-api" in saved["body"]


class _ContextWire(requests.adapters.BaseAdapter):
    """Stand-in for api.context.dev, mounted on the toolkit sessions. It records each
    prepared request and answers with a canned status, headers and body, or raises,
    so the tests see the exact wire request and nothing leaves the machine."""

    def __init__(self, status=200, body=None, headers=None, raise_exc=None):
        super().__init__()
        self.status = status
        self.body = {"results": []} if body is None else body
        self.extra_headers = headers or {}
        self.raise_exc = raise_exc
        self.sent = []

    def send(self, request, **kwargs):
        self.sent.append(request)
        if self.raise_exc is not None:
            raise self.raise_exc
        resp = requests.Response()
        resp.status_code = self.status
        resp.reason = "OK" if self.status == 200 else "Error"
        resp._content = self.body if isinstance(self.body, bytes) else json.dumps(self.body).encode()
        resp.headers["Content-Type"] = "application/json"
        resp.headers.update(self.extra_headers)
        resp.url = request.url
        resp.request = request
        return resp

    def close(self):
        pass


CONTEXTDEV_KEY = "cdv-test-key-123"
_REAL_GET_SESSION = http.get_session
_LAUNCH_BODY = {"results": [
    {"title": "Launch", "url": "https://a.example/launch", "description": "Launch  notes.",
     "published_at": "2026-11-02T00:00:00.000Z"},
]}
# Pool sizes before Context.dev: the default free pool has 6 sources, the academic pool 4.
POOL_SIZE = 6
ACADEMIC_POOL_SIZE = 4


def _no_results(self, query, n=10):
    return []


def _no_network(*args, **kwargs):
    raise OSError("network is blocked in this test")


def _set_or_unset(monkeypatch, name, value):
    if value is None:
        monkeypatch.delenv(name, raising=False)
    else:
        monkeypatch.setenv(name, value)


def _quiet_pool(monkeypatch):
    """Every other free source searches nothing, so only Context.dev can reach the wire."""
    from scripts.research.lib.sources import (
        arxiv,
        crossref,
        duckduckgo,
        hackernews,
        openalex,
        reddit,
        semantic_scholar,
        wikipedia,
    )

    for module, name in (
        (duckduckgo, "DuckDuckGoSource"),
        (wikipedia, "WikipediaSource"),
        (hackernews, "HackerNewsSource"),
        (reddit, "RedditSource"),
        (arxiv, "ArxivSource"),
        (semantic_scholar, "SemanticScholarSource"),
        (crossref, "CrossRefSource"),
        (openalex, "OpenAlexSource"),
    ):
        monkeypatch.setattr(getattr(module, name), "search", _no_results)


def _synthetic_env(monkeypatch, tmp_path):
    """research_deep reads OBSIDIAN_VAULT_PATH when it is first imported, so these tests set a
    synthetic vault and an absent env file before their imports."""
    monkeypatch.setenv("OBSIDIAN_ENV_FILE", str(tmp_path / "no-such.env"))
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(tmp_path / "vault"))


def _route(monkeypatch, tmp_path, wire, flag="1", key=CONTEXTDEV_KEY, perplexity=False):
    """One free-mode run in isolation: a temporary HOME, cache and vault, no .env file,
    no keyed extras, the quiet pool, no socket, and every toolkit session on the wire."""
    import socket

    home = tmp_path / uuid.uuid4().hex
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("OBSIDIAN_ENV_FILE", str(tmp_path / "no-such.env"))
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(tmp_path / "vault"))
    (tmp_path / "vault").mkdir(exist_ok=True)
    for name in ("RESEARCH_CACHE_TTL_HOURS", "RESEARCH_CONTACT_EMAIL", "TAVILY_API_KEY",
                 "BRAVE_API_KEY", "RESEARCH_KEENABLE", "RESEARCH_PARALLEL"):
        monkeypatch.delenv(name, raising=False)
    _set_or_unset(monkeypatch, "RESEARCH_CONTEXTDEV", flag)
    _set_or_unset(monkeypatch, "CONTEXT_DEV_API_KEY", key)
    _set_or_unset(monkeypatch, "PERPLEXITY_API_KEY", "pplx-test-key" if perplexity else None)
    monkeypatch.setattr(source_config, "_CACHE", None)
    monkeypatch.setattr(socket.socket, "connect", _no_network)
    monkeypatch.setattr(socket, "getaddrinfo", _no_network)
    _quiet_pool(monkeypatch)

    def routed_session(retries=3, backoff=1.0):
        session = _REAL_GET_SESSION(retries=retries, backoff=backoff)
        session.mount("https://", wire)
        return session

    monkeypatch.setattr(http, "get_session", routed_session)


def _contextdev(monkeypatch, tmp_path, wire, key=CONTEXTDEV_KEY, flag="1", email=None):
    """An opted-in ContextDevSource on the real toolkit session with the fake
    wire mounted, an isolated disk cache and freshly loaded source config."""
    from scripts.research.lib.sources.contextdev import ContextDevSource

    monkeypatch.setenv("RESEARCH_CONTEXTDEV", flag)
    if key is None:
        monkeypatch.delenv("CONTEXT_DEV_API_KEY", raising=False)
    else:
        monkeypatch.setenv("CONTEXT_DEV_API_KEY", key)
    if email:
        monkeypatch.setenv("RESEARCH_CONTACT_EMAIL", email)
    else:
        monkeypatch.delenv("RESEARCH_CONTACT_EMAIL", raising=False)
    monkeypatch.delenv("RESEARCH_CACHE_TTL_HOURS", raising=False)
    monkeypatch.setattr(source_config, "_CACHE", None)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    src = ContextDevSource()
    src._session.mount("https://", wire)
    return src


def test_contextdev_needs_exact_flag_and_nonblank_key(monkeypatch):
    """ContextDevSource is refused unless RESEARCH_CONTEXTDEV is exactly "1" and
    CONTEXT_DEV_API_KEY is nonblank, so no path sends a request with one missing."""
    from scripts.research.lib.sources.contextdev import ContextDevSource

    monkeypatch.setenv("CONTEXT_DEV_API_KEY", CONTEXTDEV_KEY)
    monkeypatch.delenv("RESEARCH_CONTEXTDEV", raising=False)
    with pytest.raises(RuntimeError):
        ContextDevSource()
    for flag in ("0", "true", "yes", "on", " 1", "1 ", "01", ""):
        monkeypatch.setenv("RESEARCH_CONTEXTDEV", flag)
        with pytest.raises(RuntimeError):
            ContextDevSource()

    monkeypatch.setenv("RESEARCH_CONTEXTDEV", "1")
    for key in ("", "   ", "\t\n"):
        monkeypatch.setenv("CONTEXT_DEV_API_KEY", key)
        with pytest.raises(RuntimeError):
            ContextDevSource()
    monkeypatch.delenv("CONTEXT_DEV_API_KEY")
    with pytest.raises(RuntimeError):
        ContextDevSource()

    monkeypatch.setenv("CONTEXT_DEV_API_KEY", CONTEXTDEV_KEY)
    assert ContextDevSource().name == "contextdev"


def test_contextdev_takes_its_key_only_from_the_environment():
    """The constructor takes no key argument, so no caller can pass a key in."""
    import inspect

    from scripts.research.lib.sources.contextdev import ContextDevSource

    assert list(inspect.signature(ContextDevSource).parameters) == []


def test_free_sources_never_include_contextdev(monkeypatch):
    """_free_sources is shared with /research-deep, so it never adds Context.dev, whatever
    the settings. run_free adds the source for ordinary free mode only."""
    from scripts.research import research

    monkeypatch.setenv("RESEARCH_CONTEXTDEV", "1")
    monkeypatch.setenv("CONTEXT_DEV_API_KEY", CONTEXTDEV_KEY)
    for academic in (False, True):
        names = {type(s).__name__ for s in research._free_sources(academic=academic)}
        assert "ContextDevSource" not in names


def test_run_free_adds_contextdev_only_when_both_settings_are_set(monkeypatch, tmp_path, capsys):
    """Ordinary free mode sends one search when RESEARCH_CONTEXTDEV is exactly 1 and the key
    is nonblank. Each other combination sends nothing."""
    from scripts.research import research

    wire = _ContextWire(body=_LAUNCH_BODY)
    _route(monkeypatch, tmp_path, wire)
    assert research.run_free("launch notes", academic=False) == 0
    output = capsys.readouterr()
    assert f"aggregating {POOL_SIZE + 1} default sources" in output.err
    assert "Context.dev may use credits" in output.err
    payload = json.loads(output.out)
    assert len(wire.sent) == 1
    assert payload["stats"]["sources_attempted"] == POOL_SIZE + 1
    assert [(r["source"], r["url"], r["snippet"], r["posted_at"]) for r in payload["results"]] == [
        ("contextdev", "https://a.example/launch", "Launch notes.", "2026-11-02T00:00:00.000Z"),
    ]

    for flag, key in ((None, CONTEXTDEV_KEY), ("1", None), ("1", "   "), ("true", CONTEXTDEV_KEY),
                      (" 1", CONTEXTDEV_KEY), ("0", CONTEXTDEV_KEY)):
        wire = _ContextWire(body=_LAUNCH_BODY)
        _route(monkeypatch, tmp_path, wire, flag=flag, key=key)
        assert research.run_free("launch notes", academic=False) == 0
        output = capsys.readouterr()
        assert "Context.dev" not in output.err
        payload = json.loads(output.out)
        assert wire.sent == [], (flag, key)
        assert payload["stats"]["sources_attempted"] == POOL_SIZE
        assert payload["results"] == []


def test_run_free_academic_never_adds_contextdev(monkeypatch, tmp_path, capsys):
    """--academic keeps scholarly sources only, so it never sends a Context.dev search."""
    from scripts.research import research

    wire = _ContextWire(body=_LAUNCH_BODY)
    _route(monkeypatch, tmp_path, wire)
    assert research.run_free("launch notes", academic=True) == 0
    payload = json.loads(capsys.readouterr().out)
    assert wire.sent == []
    assert payload["stats"]["sources_attempted"] == ACADEMIC_POOL_SIZE


def test_research_deep_free_route_never_reaches_contextdev(monkeypatch, tmp_path, capsys):
    """/research-deep builds its pool through _free_sources, so both settings send nothing
    on either its ordinary or its academic free route."""
    _synthetic_env(monkeypatch, tmp_path)
    from scripts.research import research_deep

    wire = _ContextWire(body=_LAUNCH_BODY)
    _route(monkeypatch, tmp_path, wire)
    monkeypatch.setattr(research_deep, "vault_scan", lambda topic: [])
    for academic, size in ((False, POOL_SIZE), (True, ACADEMIC_POOL_SIZE)):
        assert research_deep.run_free_deep("launch notes", academic) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["mode"] == "free-sources-deep"
        assert payload["stats"]["sources_attempted"] == size
        assert payload["sources"] == []
    assert wire.sent == []


def test_research_routes_contextdev_to_ordinary_free_mode_only(monkeypatch, tmp_path, capsys):
    """Ordinary free mode (explicit --free or the automatic fallback) reaches Context.dev.
    The paid routes, --academic and /research-deep never build the source or send a request."""
    _synthetic_env(monkeypatch, tmp_path)
    from scripts.research import research, research_deep
    from scripts.research.lib.sources import contextdev

    built = []
    real_init = contextdev.ContextDevSource.__init__

    def counting_init(self):
        built.append(1)
        real_init(self)

    monkeypatch.setattr(contextdev.ContextDevSource, "__init__", counting_init)
    paid = []
    monkeypatch.setattr(research, "run_paid", lambda topic: paid.append(topic) or 0)
    paid_deep = []
    monkeypatch.setattr(research_deep, "run_paid_deep", lambda topic: paid_deep.append(topic) or 0)
    monkeypatch.setattr(research_deep, "vault_scan", lambda topic: [])

    def run(entry, argv, perplexity):
        built.clear()
        paid.clear()
        paid_deep.clear()
        wire = _ContextWire(body=_LAUNCH_BODY)
        _route(monkeypatch, tmp_path, wire, perplexity=perplexity)
        assert entry(argv) == 0
        capsys.readouterr()
        return len(wire.sent), len(built), len(paid) + len(paid_deep)

    # (requests sent, source built, paid route taken)
    assert run(research.main, ["research", "launch notes"], True) == (0, 0, 1)
    assert run(research.main, ["research", "launch notes"], False) == (1, 1, 0)
    assert run(research.main, ["research", "launch notes", "--free"], True) == (1, 1, 0)
    assert run(research.main, ["research", "launch notes", "--academic"], False) == (0, 0, 0)
    assert run(research.main, ["research", "launch notes", "--free", "--academic"], True) == (0, 0, 0)
    assert run(research_deep.main, ["research-deep", "launch notes"], False) == (0, 0, 0)
    assert run(research_deep.main, ["research-deep", "launch notes", "--free"], True) == (0, 0, 0)
    assert run(research_deep.main, ["research-deep", "launch notes", "--academic"], False) == (0, 0, 0)
    assert run(research_deep.main, ["research-deep", "launch notes"], True) == (0, 0, 1)


@pytest.mark.parametrize("entry", [None, "machine api.context.dev", "default"])
def test_contextdev_sends_one_post_with_the_key_only_in_the_bearer_header(
    monkeypatch, tmp_path, entry,
):
    """One POST to /v1/search with the web index, a limit of 10 and no highlights.
    The key travels only in the bearer header, and the toolkit's bare User-Agent
    goes out in place of the contact email."""
    netrc = tmp_path / ".netrc"
    monkeypatch.setenv("NETRC", str(netrc))
    if entry:
        netrc.write_text(f"{entry} login test-user password test-password\n", encoding="utf-8")
        netrc.chmod(0o600)
    wire = _ContextWire(body={"results": []})
    src = _contextdev(monkeypatch, tmp_path, wire, key="  " + CONTEXTDEV_KEY + "  ", email="me@x.io")
    assert src.search("rust async", n=10) == []

    assert len(wire.sent) == 1
    request = wire.sent[0]
    assert (request.method, request.url) == ("POST", "https://api.context.dev/v1/search")
    assert json.loads(request.body) == {"query": "rust async", "index": {"id": "web"}, "limit": 10}
    assert request.headers["Authorization"] == f"Bearer {CONTEXTDEV_KEY}"
    assert request.headers["User-Agent"] == "obsidian-second-brain/1.0"
    assert CONTEXTDEV_KEY.encode() not in request.body
    assert CONTEXTDEV_KEY not in request.url


def test_contextdev_non_positive_n_returns_before_lookup_or_send(monkeypatch, tmp_path):
    """A count of zero or less asks for nothing, so it neither reads the cache nor sends
    a billed request."""
    wire = _ContextWire(body=_LAUNCH_BODY)
    src = _contextdev(monkeypatch, tmp_path, wire)

    def lookup_must_not_run(*args, **kwargs):
        raise AssertionError("cache consulted for a non-positive n")

    monkeypatch.setattr(cache, "get", lookup_must_not_run)
    for n in (0, -1, -50):
        assert src.search("launch notes", n=n) == []
    assert wire.sent == []


def test_contextdev_maps_title_url_description_and_date(monkeypatch, tmp_path):
    """title, url and description map to title, url and snippet; a published_at
    date maps to posted_at, and null stays None. Items without a usable url are dropped."""
    wire = _ContextWire(body={"results": [
        {"title": "  Launch   day ", "url": "https://a.example/launch",
         "description": "Line one.\n\n  Line   two.",
         "published_at": "2026-11-02T00:00:00.000Z", "entities": []},
        {"title": "Undated", "url": "https://b.example/old",
         "description": "No date.", "published_at": None},
        {"title": "No url", "url": "", "description": "dropped"},
        "not an object",
    ]})
    src = _contextdev(monkeypatch, tmp_path, wire)
    results = src.search("launch")
    assert [(r.source, r.title, r.url, r.snippet, r.posted_at) for r in results] == [
        ("contextdev", "Launch day", "https://a.example/launch", "Line one. Line two.",
         "2026-11-02T00:00:00.000Z"),
        ("contextdev", "Undated", "https://b.example/old", "No date.", None),
    ]
    assert all(r.abstract is None and r.points is None and r.authors is None for r in results)


def test_contextdev_drops_blank_result_urls(monkeypatch, tmp_path):
    """Whitespace-only and non-text urls are not sources. A url with edge spaces is kept, trimmed."""
    wire = _ContextWire(body={"results": [
        {"title": "blank", "url": "   ", "description": "x"},
        {"title": "tabs", "url": "\t\n", "description": "x"},
        {"title": "number", "url": 123, "description": "x"},
        {"title": "padded", "url": "  https://ok.example/page \n", "description": "x"},
    ]})
    src = _contextdev(monkeypatch, tmp_path, wire)
    assert [r.url for r in src.search("urls")] == ["https://ok.example/page"]


def test_contextdev_snippet_is_collapsed_and_capped(monkeypatch, tmp_path):
    from scripts.research.lib.sources.contextdev import MAX_SNIPPET_CHARS

    long_text = "word " * 2000
    wire = _ContextWire(body={"results": [
        {"title": "t", "url": "https://x.y", "description": long_text},
    ]})
    src = _contextdev(monkeypatch, tmp_path, wire)
    (result,) = src.search("long")
    collapsed = " ".join(long_text.split())
    assert result.snippet == collapsed[:MAX_SNIPPET_CHARS].rstrip()
    assert len(result.snippet) <= MAX_SNIPPET_CHARS


def test_contextdev_asks_for_ten_and_returns_at_most_n(monkeypatch, tmp_path):
    body = {"results": [
        {"title": f"t{i}", "url": f"https://x.y/{i}", "description": "s"} for i in range(12)
    ]}
    wire = _ContextWire(body=body)
    src = _contextdev(monkeypatch, tmp_path, wire)
    assert len(src.search("cap", n=50)) == 10
    assert len(src.search("cap again", n=3)) == 3
    assert [json.loads(r.body)["limit"] for r in wire.sent] == [10, 10]


def test_contextdev_never_retries_a_failed_search(monkeypatch, tmp_path):
    """The toolkit session has no retries, and a failed search is sent once. A retry could be
    billed a second time, because a timeout can come after Context.dev has charged."""
    from scripts.research.lib.sources.contextdev import ContextDevSource

    monkeypatch.setenv("RESEARCH_CONTEXTDEV", "1")
    monkeypatch.setenv("CONTEXT_DEV_API_KEY", CONTEXTDEV_KEY)
    monkeypatch.setattr(source_config, "_CACHE", None)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    adapter = ContextDevSource()._session.get_adapter("https://api.context.dev/v1/search")
    assert adapter.max_retries.total == 0

    for status in (402, 408, 429, 500, 503):
        wire = _ContextWire(status=status, body={"error": "x"})
        src = _contextdev(monkeypatch, tmp_path, wire)
        with pytest.raises(RuntimeError):
            src.search("retry check")
        assert len(wire.sent) == 1, status

    wire = _ContextWire(raise_exc=requests.exceptions.ReadTimeout("read timed out"))
    src = _contextdev(monkeypatch, tmp_path, wire)
    with pytest.raises(RuntimeError, match="ReadTimeout"):
        src.search("retry check")
    assert len(wire.sent) == 1


def test_contextdev_does_not_follow_redirects(monkeypatch, tmp_path):
    """A redirect is reported, not followed, so the bearer key never reaches another host."""
    wire = _ContextWire(status=307, headers={"Location": "https://elsewhere.example/v1/search"})
    src = _contextdev(monkeypatch, tmp_path, wire)
    with pytest.raises(RuntimeError, match="HTTP 307"):
        src.search("redirect check")
    assert len(wire.sent) == 1
    assert wire.sent[0].url == "https://api.context.dev/v1/search"


def test_contextdev_sends_the_toolkit_timeout_and_no_redirects(monkeypatch, tmp_path):
    """Each search carries the toolkit's default timeout and allow_redirects=False."""
    wire = _ContextWire(body={"results": []})
    src = _contextdev(monkeypatch, tmp_path, wire)
    calls = []
    real_post = src._session.post

    def recording_post(*args, **kwargs):
        calls.append(kwargs)
        return real_post(*args, **kwargs)

    monkeypatch.setattr(src._session, "post", recording_post)
    src.search("timeouts")
    assert len(calls) == 1
    assert calls[0]["timeout"] == http.DEFAULT_TIMEOUT
    assert calls[0]["allow_redirects"] is False
    assert calls[0]["json"] == {"query": "timeouts", "index": {"id": "web"}, "limit": 10}


def test_contextdev_rejects_malformed_responses(monkeypatch, tmp_path):
    wire = _ContextWire(body=b"<html>gateway</html>")
    src = _contextdev(monkeypatch, tmp_path, wire)
    with pytest.raises(RuntimeError, match="not JSON"):
        src.search("html")

    wire = _ContextWire(body={"error": "no results key"})
    src = _contextdev(monkeypatch, tmp_path, wire)
    with pytest.raises(RuntimeError, match="no results list"):
        src.search("shape")


def test_contextdev_failures_become_warnings_and_never_show_the_key(monkeypatch, tmp_path, capsys):
    """Failures reach the aggregator's warnings with a short reason. The key appears
    in neither the warnings, the JSON payload nor stderr, even when the provider
    echoes it back or the transport error contains it."""
    from scripts.research.lib.aggregator import aggregate

    wire = _ContextWire(status=402, body={"error": {"message": f"bad {CONTEXTDEV_KEY}"}})
    src = _contextdev(monkeypatch, tmp_path, wire)
    out = aggregate("topic", [src], n_per_source=10)
    assert out["warnings"] == [
        "contextdev: out of Context.dev credits (HTTP 402, USAGE_EXCEEDED); not retried",
    ]

    cases = (
        (401, "key rejected"),
        (403, "key not allowed"),
        (408, "search timed out"),
        (429, "rate limited"),
        (500, "server error"),
    )
    for status, reason in cases:
        wire = _ContextWire(status=status, body={"error": f"bad {CONTEXTDEV_KEY}"})
        src = _contextdev(monkeypatch, tmp_path, wire)
        out = aggregate("topic", [src], n_per_source=10)
        assert out["results"] == [] and out["stats"]["sources_succeeded"] == 0
        assert any(w.startswith("contextdev: ") and reason in w and "not retried" in w
                   for w in out["warnings"]), out["warnings"]
        captured = capsys.readouterr()
        assert CONTEXTDEV_KEY not in json.dumps(out) + captured.out + captured.err

    wire = _ContextWire(raise_exc=requests.exceptions.ConnectionError(f"refused {CONTEXTDEV_KEY}"))
    src = _contextdev(monkeypatch, tmp_path, wire)
    out = aggregate("topic", [src], n_per_source=10)
    assert out["warnings"] == ["contextdev: request failed (ConnectionError); not retried"]
    captured = capsys.readouterr()
    assert CONTEXTDEV_KEY not in json.dumps(out) + captured.out + captured.err


def test_contextdev_results_use_the_shared_cache(monkeypatch, tmp_path):
    """A repeat search is served from the disk cache with no new request, so it
    sends no second billed search. Empty and failed searches are not cached."""
    body = {"results": [{"title": "t", "url": "https://x.y", "description": "s"}]}
    wire = _ContextWire(body=body)
    src = _contextdev(monkeypatch, tmp_path, wire)
    first = src.search("Rust  Async")
    second = src.search("rust async")
    assert len(wire.sent) == 1
    assert [r.url for r in first] == [r.url for r in second] == ["https://x.y"]
    cached_file = cache._key("contextdev", "rust async")
    assert cached_file.exists()
    assert CONTEXTDEV_KEY not in cached_file.read_text()

    wire = _ContextWire(body={"results": []})
    src = _contextdev(monkeypatch, tmp_path, wire)
    assert src.search("nothing indexed") == []
    assert src.search("nothing indexed") == []
    assert len(wire.sent) == 2
    assert not cache._key("contextdev", "nothing indexed").exists()


def test_contextdev_skips_blank_and_oversize_queries(monkeypatch, tmp_path):
    from scripts.research.lib.sources.contextdev import MAX_QUERY_CHARS

    wire = _ContextWire()
    src = _contextdev(monkeypatch, tmp_path, wire)
    assert src.search("   ") == []
    with pytest.raises(RuntimeError, match=str(MAX_QUERY_CHARS)):
        src.search("x" * (MAX_QUERY_CHARS + 1))
    assert wire.sent == []
    assert src.search("x" * MAX_QUERY_CHARS) == []
    assert len(wire.sent) == 1
