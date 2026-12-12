"""
Estimated cost of LLM calls, in USD per million tokens.

Sources: Anthropic's published list prices for Claude (cached 2026-11-03 in the Claude API reference). Where the reference gives
no cache price for a model, the cache columns use Anthropic's standard multipliers (read 0.1 x input, 5-minute write
1.25 x input) and are marked `derived`. Costs are ESTIMATES: they ignore batch / fast-mode / regional pricing and are not an
invoice. A model missing from the table has an unknown cost (None), never a guessed one; the usage guard refuses to run a
model with an unknown price when a cost limit is configured.

Override or extend with PATCHPROOF_LLM_PRICING_JSON, e.g.
    {"claude-opus-5-5": {"input": 4, "output": 20, "cache_read": 0.2, "cache_write": 5}}
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from decimal import Decimal
from typing import Mapping, Optional

from app.agents.core.errors import ConfigurationError

from .base import Usage

MILLION = Decimal(1_000_000)


@dataclass(frozen=True)
class Price:
    input: Decimal
    output: Decimal
    cache_read: Decimal
    cache_write: Decimal
    derived: bool = False                           # cache prices from the standard multipliers, not a published figure


def _p(i, o, cr=None, cw=None) -> Price:
    i, o = Decimal(str(i)), Decimal(str(o))
    derived = cr is None or cw is None
    return Price(i, o, Decimal(str(cr)) if cr is not None else i * Decimal("0.1"),
                 Decimal(str(cw)) if cw is not None else i * Decimal("1.25"), derived)


DEFAULT_PRICES: dict[str, Price] = {
    "claude-opus-5-5": _p(4, 20, 0.20, 5.00),
    "claude-sonnet-5-5": _p(2, 10, 0.10, 2.50),
    "claude-haiku-5-5": _p(0.10, 0.50),             # prompts up to 100K tokens; longer prompts cost more (not modelled)
    "claude-fable-5-2": _p(8, 40, 0.20),
    "claude-opus-5": _p(5, 25),
    "claude-sonnet-5": _p(2, 10),
    "claude-opus-4-8": _p(5, 25),
    "claude-opus-4-7": _p(5, 25),
    "claude-opus-4-6": _p(5, 25),
    "claude-sonnet-4-6": _p(3, 15),
    "claude-haiku-4-5": _p(1, 5),
}


def load_prices(env: Mapping[str, str] | None = None) -> dict[str, Price]:
    env = os.environ if env is None else env
    prices = dict(DEFAULT_PRICES)
    raw = env.get("PATCHPROOF_LLM_PRICING_JSON")
    if raw:
        try:
            extra = json.loads(raw)
            for model, p in extra.items():
                prices[model] = _p(p["input"], p["output"], p.get("cache_read"), p.get("cache_write"))
        except (ValueError, KeyError, TypeError, AttributeError):
            raise ConfigurationError("PATCHPROOF_LLM_PRICING_JSON must map model -> {input, output[, cache_read, cache_write]}.")
    return prices


class PriceBook:
    def __init__(self, prices: Mapping[str, Price] | None = None):
        self._prices = dict(load_prices() if prices is None else prices)

    def price(self, model: str) -> Optional[Price]:
        return self._prices.get(model)

    def cost(self, model: str, usage: Usage) -> Optional[Decimal]:
        p = self.price(model)
        if p is None:
            return None
        total = (p.input * usage.input_tokens + p.output * usage.output_tokens
                 + p.cache_read * usage.cache_read_tokens + p.cache_write * usage.cache_write_tokens)
        return (total / MILLION).quantize(Decimal("0.000001"))

    def worst_case_cost(self, model: str, input_tokens: int, output_tokens: int) -> Optional[Decimal]:
        """Upper bound for a call: every input token billed as a cache write (the dearest input class) and the full output."""
        p = self.price(model)
        if p is None:
            return None
        dearest_input = max(p.input, p.cache_write)
        return ((dearest_input * input_tokens + p.output * output_tokens) / MILLION).quantize(Decimal("0.000001"))
