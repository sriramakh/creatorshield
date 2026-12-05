"""What each AI call cost: token counts from the provider, priced with a fixed table.

Every review and chat answer adds one ``ai_usage`` row (kept for ``USAGE_STATS_RETENTION_DAYS``,
long after the review itself is deleted), so the real cost per review, per chat and per account
can be read back. Prices are OpenAI's list prices in US dollars per million tokens, as published
when they were last checked; update the table when OpenAI changes them. A model missing from the
table is still logged, with no cost.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Price:
    input: float  # USD per 1M uncached input tokens
    cached_input: float  # USD per 1M cached input tokens
    output: float  # USD per 1M output tokens (reasoning tokens included)


# Checked 2026-12-05. Model IDs from OpenAI are matched exactly, then by prefix (dated snapshots).
PRICES: dict[str, Price] = {
    "gpt-6.2-sol": Price(2.00, 0.10, 10.00),
    "gpt-6-luna": Price(0.10, 0.01, 0.50),
    "gpt-5": Price(1.25, 0.125, 10.00),
}


def price_of(model: str | None) -> Price | None:
    if not model:
        return None
    if model in PRICES:
        return PRICES[model]
    # "gpt-5-2025-08-07" -> "gpt-5"; the longest matching name wins ("gpt-6.2-sol" over "gpt-6").
    matches = [name for name in PRICES if model.startswith(name + "-")]
    return PRICES[max(matches, key=len)] if matches else None


def cost_usd(model: str | None, usage: dict[str, Any]) -> float | None:
    price = price_of(model)
    if price is None:
        return None
    total_in = int(usage.get("input_tokens") or 0)
    cached = min(int(usage.get("cached_tokens") or 0), total_in)
    out = int(usage.get("output_tokens") or 0)
    dollars = (
        (total_in - cached) * price.input + cached * price.cached_input + out * price.output
    ) / 1_000_000
    return round(dollars, 6)


def openai_usage(usage: Any) -> dict[str, Any]:
    """Token counts from an OpenAI Chat Completions ``usage`` object (any field may be missing)."""
    if usage is None:
        return {}
    prompt_details = getattr(usage, "prompt_tokens_details", None)
    completion_details = getattr(usage, "completion_tokens_details", None)
    return {
        "input_tokens": getattr(usage, "prompt_tokens", None),
        "cached_tokens": getattr(prompt_details, "cached_tokens", None) or 0,
        "output_tokens": getattr(usage, "completion_tokens", None),
        "reasoning_tokens": getattr(completion_details, "reasoning_tokens", None) or 0,
    }


def record(
    db: Session,
    *,
    kind: str,
    model: str | None,
    usage: dict[str, Any] | None,
    analysis_id: uuid.UUID | None,
) -> None:
    """Add an ``ai_usage`` row in the caller's transaction (the caller's workspace owns it)."""
    from app.models import AiUsage

    usage = usage or {}
    if not usage.get("input_tokens") and not usage.get("output_tokens"):
        return  # mock provider or no usage reported: nothing was billed
    db.add(
        AiUsage(
            kind=kind,
            model=(model or "")[:64],
            analysis_id=analysis_id,
            input_tokens=int(usage.get("input_tokens") or 0),
            cached_tokens=int(usage.get("cached_tokens") or 0),
            output_tokens=int(usage.get("output_tokens") or 0),
            reasoning_tokens=int(usage.get("reasoning_tokens") or 0),
            cost_usd=cost_usd(model, usage),
        )
    )
