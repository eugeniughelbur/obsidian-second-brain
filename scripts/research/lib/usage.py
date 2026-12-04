# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""Soft cost tracking for paid API calls (Grok, Perplexity, Gemini).
No blocking, just visibility - and fail-soft: a broken ledger must never
abort the research call it is observing (fork-insights round 2, the
api-ledger fork's pattern)."""

import json
import os
import sys
from datetime import datetime
from pathlib import Path

from .config import USAGE_LOG


def _ledger() -> Path:
    """The ledger file. RESEARCH_USAGE_LOG moves it. The test suite sets it, so
    stubbed paid calls never land in the developer's real ledger. It is read on
    every call, because a test module can import this before any fixture runs."""
    override = os.environ.get("RESEARCH_USAGE_LOG", "").strip()
    return Path(override).expanduser() if override else USAGE_LOG

# Pricing per 1M tokens (as of 2026-04, https://docs.x.ai/docs/models)
#
# STALE - do not trust for models not listed here. GET https://api.x.ai/v1/models now
# returns authoritative per-token pricing (prompt_text_token_price /
# completion_text_token_price), and it disagrees with this table: grok-4.3 reports a
# 2:1 completion:prompt ratio, not the 5:1 assumed below. Unknown models fall back to
# the grok-4.20-reasoning rate and are flagged via `is_estimate` so the number is not
# reported as if it were exact.
GROK_PRICING = {
    "grok-4.20-reasoning": {"input": 3.00, "output": 15.00},
    "grok-4": {"input": 3.00, "output": 15.00},
    "grok-3": {"input": 2.00, "output": 10.00},
}

# Pricing per 1M tokens (as of 2026-07, docs.perplexity.ai/getting-started/pricing;
# request fees not modeled - this is an estimate for visibility, not billing).
PERPLEXITY_PRICING = {
    "sonar": {"input": 1.00, "output": 1.00},
    "sonar-pro": {"input": 3.00, "output": 15.00},
    "sonar-deep-research": {"input": 2.00, "output": 8.00},
}


def is_estimate(model: str) -> bool:
    """True when we have no real rate for this model and are guessing."""
    return model not in GROK_PRICING


def estimate_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    rates = GROK_PRICING.get(model, GROK_PRICING["grok-4.20-reasoning"])
    return (input_tokens / 1_000_000) * rates["input"] + (output_tokens / 1_000_000) * rates["output"]


def estimate_perplexity_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    rates = PERPLEXITY_PRICING.get(model)
    if not rates:
        return 0.0  # unknown model: log tokens, don't invent a price
    return (input_tokens / 1_000_000) * rates["input"] + (output_tokens / 1_000_000) * rates["output"]


def log_call(command: str, model: str, input_tokens: int, output_tokens: int, cost_usd: float, extra: dict | None = None) -> None:
    """Append one JSONL line to the usage ledger. Fail-soft by contract: any
    OS or encoding failure warns on stderr and returns - the paid call this
    observes already succeeded, and observability must never break it."""
    try:
        ledger = _ledger()
        ledger.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "command": command,
            "model": model,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cost_usd": round(cost_usd, 4),
        }
        if extra:
            entry.update(extra)
        with ledger.open("a") as f:
            f.write(json.dumps(entry) + "\n")
    except Exception as e:  # noqa: BLE001 - ledger is observability, never fatal
        print(f"[usage ledger] could not record call ({e}); continuing", file=sys.stderr)


def month_total() -> tuple[float, int]:
    ledger = _ledger()
    if not ledger.exists():
        return 0.0, 0
    now = datetime.now()
    month_prefix = now.strftime("%Y-%m")
    total = 0.0
    count = 0
    for line in ledger.read_text().splitlines():
        try:
            entry = json.loads(line)
            if entry["ts"].startswith(month_prefix):
                total += entry["cost_usd"]
                count += 1
        except (json.JSONDecodeError, KeyError):
            continue
    return total, count
