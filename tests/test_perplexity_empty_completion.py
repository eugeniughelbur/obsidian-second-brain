"""An empty Perplexity completion must raise, never return "".

No network: `requests.post` is stubbed with recorded response shapes.

Why this is a test and not a comment. `max_tokens` on a reasoning model is the
whole allowance, and the reasoning is spent first and is not itemized in
`completion_tokens`, so a budget the model can exhaust comes back with
`completion_tokens: 0`, empty content, and `finish_reason: "stop"` - a success by
every field a caller checks. Measured on sonar-reasoning-pro with a ~4k-token
prompt: 3500 through 5000 all returned nothing this way.

Every caller writes `result["text"]` into a vault note, so returning "" saves an
empty note under a real title and skips the fallback each call site already has.
That is worse than a visible failure, which is what the guard makes it.
"""

from __future__ import annotations

import os

import pytest

# Must run before the import below. `config.py` resolves OBSIDIAN_VAULT_PATH at
# import time and raises SystemExit when it is unset, and importing perplexity
# reaches it through usage.py. On a machine with no vault - which is every CI
# runner - that SystemExit escapes during collection and takes down the whole
# suite, not just this file: pytest reports INTERNALERROR and runs zero tests.
# setdefault so a real local vault is never overridden. Nothing here touches the
# filesystem; requests.post is stubbed in every test.
os.environ.setdefault("OBSIDIAN_VAULT_PATH", "/nonexistent/vault-for-tests")

from scripts.research.lib import perplexity  # noqa: E402


class _FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = "stub"

    def json(self) -> dict:
        return self._payload


def _payload(content: str, *, output_tokens: int, status: str = "completed", results: list | None = None) -> dict:
    """The Agent API shape, as returned live by /v1/agent on 2026-12-04."""
    return {
        "status": status,
        "model": "openai/gpt-6-luna",
        "effort": "low@2026-11-11.0",
        "output": [
            {"type": "search_results", "results": results or []},
            {"type": "message", "role": "assistant", "status": status,
             "content": [{"type": "output_text", "text": content, "annotations": []}]},
        ],
        "usage": {"input_tokens": 3994, "output_tokens": output_tokens,
                  "total_tokens": 3994 + output_tokens, "cost": {"currency": "USD", "total_cost": 0.00164}},
    }


@pytest.fixture(autouse=True)
def _no_key_lookup(monkeypatch):
    monkeypatch.setattr(perplexity, "PERPLEXITY_API_KEY", lambda: "test-key")


def _stub(monkeypatch, payload: dict) -> list[int]:
    """Returns a mutable call counter so a test can assert there was no retry."""
    calls: list[int] = []

    def fake_post(*_a, **_kw):
        calls.append(1)
        return _FakeResponse(payload)

    monkeypatch.setattr(perplexity.requests, "post", fake_post)
    return calls


def test_empty_completion_raises_instead_of_returning_blank_text(monkeypatch):
    """The exact shape measured at max_tokens=3500: stop, 0 tokens, no content."""
    calls = _stub(monkeypatch, _payload("", output_tokens=0))

    with pytest.raises(RuntimeError) as excinfo:
        perplexity.call("synthesize this", model="sonar-reasoning-pro", max_tokens=3500)

    message = str(excinfo.value)
    # The message has to name the budget, or the next person reads "empty
    # completion" as a provider outage and retries into the same wall.
    assert "max_tokens=3500" in message
    assert "empty completion" in message
    # No retry: when the budget is the cause it is deterministic, and retrying
    # bills the input again for the same nothing.
    assert len(calls) == 1


def test_whitespace_only_completion_also_raises(monkeypatch):
    """`.strip()` runs before the check, so blank-but-not-empty must not slip past."""
    _stub(monkeypatch, _payload("\n\n   \n", output_tokens=4))

    with pytest.raises(RuntimeError):
        perplexity.call("synthesize this", model="sonar-reasoning-pro", max_tokens=3500)


def test_reasoning_only_completion_raises(monkeypatch):
    """An unclosed <think> is stripped to nothing by the existing rule above the
    guard. Before the guard that produced "" with no error at all."""
    _stub(monkeypatch, _payload("<think>weighing the sources", output_tokens=500,
                                status="incomplete"))

    with pytest.raises(RuntimeError):
        perplexity.call("synthesize this", model="sonar-reasoning-pro", max_tokens=3500)


def test_real_answer_still_returns_normally(monkeypatch):
    """The guard must not fire on a short-but-genuine answer."""
    _stub(monkeypatch, _payload("## What's New\n- a fact (2026-08, example.com)",
                                output_tokens=18))

    result = perplexity.call("synthesize this", model="sonar-reasoning-pro", max_tokens=16000)

    assert result["text"].startswith("## What's New")
    assert result["model"] == "openai/gpt-6-luna (perplexity low@2026-11-11.0)"


def test_think_block_is_still_stripped_from_a_real_answer(monkeypatch):
    """Guard added below the existing strip, so closed reasoning still comes off."""
    _stub(monkeypatch, _payload("<think>deliberating</think>\n## Synthesis\n- point",
                                output_tokens=40))

    result = perplexity.call("synthesize this", model="sonar-reasoning-pro", max_tokens=16000)

    assert "<think>" not in result["text"]
    assert result["text"].startswith("## Synthesis")


def test_request_goes_to_the_agent_api_with_the_mapped_effort(monkeypatch):
    """Perplexity closed /chat/completions (403 chat_completions_not_available).
    The Sonar names in callers and .env files must keep working."""
    sent: list[tuple[str, dict]] = []

    def fake_post(url, *, json, **_kw):
        sent.append((url, json))
        return _FakeResponse(_payload("answer", output_tokens=3))

    monkeypatch.setattr(perplexity.requests, "post", fake_post)
    for model in ("sonar-pro", "sonar-reasoning-pro", "sonar-deep-research", "medium"):
        perplexity.call("q", model=model, max_tokens=900)

    assert {url for url, _ in sent} == {"https://api.perplexity.ai/v1/agent"}
    assert [body["effort"] for _, body in sent] == ["medium", "high", "high", "medium"]
    # Above `fast` the allowance covers the whole run, so it is the run cap, not 900.
    assert sent[0][1] == {"effort": "medium", "input": "q", "max_output_tokens": 25_000}
    # `high` searches inside programs and lists no sources unless web_search is named.
    assert sent[1][1] == {"effort": "high", "input": "q", "max_output_tokens": 25_000,
                          "tools": [{"type": "web_search"}]}

    perplexity.call("q", model="sonar", max_tokens=900)
    assert sent[-1][1] == {"effort": "fast", "input": "q", "max_output_tokens": 900}


def _sent_body(monkeypatch, **call_kwargs) -> dict:
    sent: list[dict] = []

    def fake_post(url, *, json, **_kw):
        sent.append(json)
        return _FakeResponse(_payload("answer", output_tokens=3))

    monkeypatch.setattr(perplexity.requests, "post", fake_post)
    perplexity.call("q", **call_kwargs)
    return sent[-1]


@pytest.mark.parametrize("model", ["sonar-pro", "sonar-deep-research", "medium@2026-11-11.0", "xhigh"])
def test_every_level_above_fast_sends_the_run_cap(monkeypatch, model):
    """The 2026-11-11 effort versions set no output limit, so a run with none has no
    ceiling on what it costs. Every level above `fast` gets the generous cap."""
    assert _sent_body(monkeypatch, model=model, max_tokens=900)["max_output_tokens"] == 25_000


def test_a_caller_asking_for_more_than_the_cap_gets_its_size(monkeypatch):
    """Above `fast`, a caller that asks for more than the cap gets what it asked for."""
    assert _sent_body(monkeypatch, model="sonar-pro", max_tokens=40_000)["max_output_tokens"] == 40_000


def test_a_run_cut_short_names_its_output_limit(monkeypatch):
    """When a run hits the cap, the error says which limit it hit."""
    _stub(monkeypatch, _payload("half an ans", output_tokens=25_000, status="incomplete"))

    with pytest.raises(RuntimeError, match="output limit for this run was 25000 tokens"):
        perplexity.call("q", model="sonar-pro")


def test_fast_keeps_the_callers_answer_size(monkeypatch):
    """Guard, passes before and after the cap: at `fast` the allowance is the answer."""
    assert _sent_body(monkeypatch, model="sonar", max_tokens=900)["max_output_tokens"] == 900


def test_sources_follow_the_markers_in_the_text(monkeypatch):
    _stub(monkeypatch, _payload("a [web:2] b [web:1]", output_tokens=9, results=[
        {"id": 2, "url": "https://two.example", "title": "Two"},
        {"id": 1, "url": "https://one.example", "title": "One"},
    ]))

    result = perplexity.call("q", model="sonar-reasoning-pro")

    assert result["text"] == "a [2] b [1]"
    assert [c["url"] for c in result["citations"]] == ["https://one.example", "https://two.example"]


def test_failed_run_inside_a_200_raises(monkeypatch):
    payload = _payload("partial", output_tokens=1, status="failed")
    payload["error"] = {"message": "upstream model error"}
    _stub(monkeypatch, payload)

    with pytest.raises(RuntimeError, match="upstream model error"):
        perplexity.call("q", model="sonar-pro")


@pytest.mark.parametrize("status", ["cancelled", "incomplete"])
def test_unfinished_run_raises_instead_of_returning_partial_text(monkeypatch, status):
    _stub(monkeypatch, _payload("half an ans", output_tokens=5, status=status))

    with pytest.raises(RuntimeError, match=status):
        perplexity.call("q", model="sonar-pro")


def test_read_timeout_is_not_sent_again(monkeypatch):
    """The first run may still be billing, so a retry would pay twice."""
    calls = []

    def slow_post(*_a, **_kw):
        calls.append(1)
        raise perplexity.requests.ReadTimeout("slow")

    monkeypatch.setattr(perplexity.requests, "post", slow_post)
    with pytest.raises(RuntimeError, match="no answer within 600s"):
        perplexity.call("q", model="sonar-pro")
    assert len(calls) == 1
