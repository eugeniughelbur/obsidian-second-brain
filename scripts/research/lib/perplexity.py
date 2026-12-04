# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""Perplexity client. Uses the Agent API at /v1/agent.

Perplexity ended Sonar Chat Completions support on 2026-09-27. Its guide says some
requests keep working during a gradual rollout, but /chat/completions answered 403
`chat_completions_not_available` for every model tried on 2026-12-04. The Sonar model
names callers and .env files still use are mapped to Agent API effort levels, following
Perplexity's guide:
https://docs.perplexity.ai/docs/agent-api/migrate-from-sonar/overview.md
"""

import re
import time
from typing import Any

import requests

from . import usage
from .config import PERPLEXITY_API_KEY, PERPLEXITY_DEEP_MODEL, PERPLEXITY_RESEARCH_MODEL

API_URL = "https://api.perplexity.ai/v1/agent"

# From Perplexity's migration guide, except sonar-reasoning: the guide does not list it,
# so it follows sonar-reasoning-pro. Any other value is sent as an effort level as it is
# ("medium", "fast@2026-11-11.0"), so .env can name one directly.
EFFORT_FOR_SONAR = {
    "sonar": "fast",
    "sonar-pro": "fast",
    "sonar-reasoning": "low",
    "sonar-reasoning-pro": "low",
    "sonar-deep-research": "high",
}
MAX_RETRIES = 3
BACKOFF_SECONDS = (1, 3, 8)

# Reasoning models can wrap their deliberation in <think>...</think>.
# Strip it before returning to keep the output clean.
_THINK_BLOCK = re.compile(r"<think>.*?</think>\s*", re.DOTALL | re.IGNORECASE)

# `low` and above cite as [web:3] where `fast` cites as [3]. Notes use one form.
_WEB_MARKER = re.compile(r"\[web:(\d+)\]")


def _parse_output(data: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """Answer text and sources from the typed `output` list. The [n] markers in the
    text refer to a source's `id`, so sources come back in id order."""
    parts: list[str] = []
    sources: dict[Any, dict[str, Any]] = {}
    for item in data.get("output") or []:
        if item.get("type") == "message":
            parts += [c.get("text") or "" for c in item.get("content") or [] if c.get("type") == "output_text"]
        elif item.get("type") == "search_results":
            for result in item.get("results") or []:
                sources.setdefault(result.get("id") or result.get("url"), result)
    ordered = sorted(sources.values(), key=lambda r: r["id"] if isinstance(r.get("id"), int) else len(sources) + 1)
    return _WEB_MARKER.sub(r"[\1]", "".join(parts)), ordered


def call(prompt: str, *, model: str | None = None, deep: bool = False, max_tokens: int = 4000, command: str = "research") -> dict[str, Any]:
    model = model or (PERPLEXITY_DEEP_MODEL if deep else PERPLEXITY_RESEARCH_MODEL)
    effort = EFFORT_FOR_SONAR.get(model, model)
    headers = {
        "Authorization": f"Bearer {PERPLEXITY_API_KEY()}",
        "Content-Type": "application/json",
    }
    body = {
        "effort": effort,
        "input": prompt,
        "max_output_tokens": max_tokens,
    }
    timeout = 120 if effort.startswith("fast") else 300

    last_err: Exception | None = None
    for attempt in range(MAX_RETRIES):
        try:
            r = requests.post(API_URL, json=body, headers=headers, timeout=timeout)
            if r.status_code == 200:
                data = r.json()
                # The Agent API reports a failed run inside a 200.
                if data.get("status") == "failed" or data.get("error"):
                    raise RuntimeError(f"Perplexity run failed: {str(data.get('error'))[:500]}")
                text, citations = _parse_output(data)
                text = _THINK_BLOCK.sub("", text)
                # Handle unclosed <think> (truncated mid-reasoning) - drop everything from it onward
                if "<think>" in text:
                    text = text.split("<think>")[0]
                text = text.strip()
                # An empty completion is a failure, and it has to be raised rather
                # than returned: every caller writes `result["text"]` straight into a
                # vault note, so returning "" saves an empty note under a real title
                # and never trips the fallback each call site already has. It happens
                # for a mundane reason - a reasoning model spends max_tokens on
                # reasoning first, so a budget it can exhaust leaves nothing visible
                # and can still report success. No retry: when the cause is
                # the budget it is deterministic, and three more calls bill the input
                # again to produce the same nothing.
                if not text:
                    raise RuntimeError(
                        f"{model} returned an empty completion "
                        f"(output_tokens={(data.get('usage') or {}).get('output_tokens')}, "
                        f"status={data.get('status')}). "
                        f"With max_tokens={max_tokens}, the most likely cause is that the "
                        "allowance left no room for a visible answer - raise it."
                    )
                # Record the paid call in the shared usage ledger (fail-soft;
                # log_call itself never raises). The Agent API reports what the call
                # cost; the rate table is only the fallback when it does not.
                u = data.get("usage") or {}
                in_tok = int(u.get("input_tokens") or 0)
                out_tok = int(u.get("output_tokens") or 0)
                cost = (u.get("cost") or {}).get("total_cost")
                if cost is None:
                    cost = usage.estimate_perplexity_cost(model, in_tok, out_tok)
                # What answered, not what was asked for: the effort level picks the model.
                served = f"{data.get('model') or 'unknown'} (perplexity {data.get('effort') or effort})"
                usage.log_call(command, served, in_tok, out_tok, float(cost), extra={"provider": "perplexity"})
                return {
                    "text": text,
                    "citations": citations,
                    "model": served,
                    "raw": data,
                }
            if r.status_code in (429, 500, 502, 503, 504):
                wait = BACKOFF_SECONDS[min(attempt, len(BACKOFF_SECONDS) - 1)]
                print(f"[Perplexity {r.status_code}, retrying in {wait}s...]")
                time.sleep(wait)
                continue
            raise RuntimeError(f"Perplexity API error {r.status_code}: {r.text[:500]}")
        except requests.RequestException as e:
            last_err = e
            wait = BACKOFF_SECONDS[min(attempt, len(BACKOFF_SECONDS) - 1)]
            print(f"[Perplexity network error: {e}, retrying in {wait}s...]")
            time.sleep(wait)

    raise RuntimeError(f"Perplexity API failed after {MAX_RETRIES} retries: {last_err}")
