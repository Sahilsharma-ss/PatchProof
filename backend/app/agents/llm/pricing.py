"""
Estimated cost of LLM calls, in USD per million tokens.

Sources: Anthropic's published list prices for Claude (cached 2026-11-03 in the Claude API reference). Where the reference gives
no cache price for a model, the cache columns use Anthropic's standard multipliers (read 0.1 x input, 5-minute write
1.25 x input) and are marked `derived`. Costs are ESTIMATES: they ignore batch / fast-mode / regional pricing and are not an
invoice. A model missing from the table has an unknown cost (None), never a guessed one; the usage guard refuses to run a
model with an unknown price when a cost limit is configured.

Gemini: Google's published Standard-tier list prices (Gemini API pricing page, read 2026-12-12). Only models whose prices were
read verbatim are listed; others have an unknown cost until added with PATCHPROOF_LLM_PRICING_JSON. gemini-3.8-flash and
gemini-3.6-flash use the price announced from 2027-01-01 (twice the 2026 price), an upper bound across that change. Gemini caching
is implicit; cache writes are not billed separately today, so cache_write keeps the derived 1.25 x input as a safe bound (it only
affects worst-case reservations: Gemini reports no cache writes). With GEMINI_BILLING=free every Gemini model costs $0: the free
tier is not billed, so cost limits stop constraining Gemini calls while token and call limits still do.

Override or extend with PATCHPROOF_LLM_PRICING_JSON, e.g.
    {"claude-opus-5-5": {"input": 4, "output": 20, "cache_read": 0.2, "cache_write": 5}}
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from decimal import Decimal
from typing import Mapping, Optional, Sequence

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
    "gemini-4-carbon": _p(4, 20, 0.20),
    "gemini-4-neon": _p(3, 15, 0.15),
    "gemini-4-hydrogen": _p(1.50, 7.50, 0.075),
    "gemini-3.8-flash": _p(1.50, 7.50, 0.15),
    "gemini-3.6-flash": _p(1.50, 7.50, 0.15),
}
FREE = Price(Decimal(0), Decimal(0), Decimal(0), Decimal(0))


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
    if (env.get("GEMINI_BILLING") or "").strip().lower() == "free":
        gemini = {m for m in prices if m.startswith("gemini-")}
        model = (env.get("LLM_MODEL") or "").strip()
        if model.startswith("gemini-"):
            gemini.add(model)
        prices.update({m: FREE for m in gemini})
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

    def ceiling(self, model: str, fallback_models: Optional[Sequence[str]] = None) -> Optional[Price]:
        """
        The dearest price a call to `model` can be billed at, given where the provider may route it:
          fallback_models None      no fallback: the model's own price
          fallback_models ()        the provider chooses (server-side "default" routing): every priced model is a candidate
          fallback_models (m, ...)  the model or any of the named ones
        None when the model itself, or a named fallback, has no price (a cost limit then cannot be enforced).
        """
        own = self.price(model)
        if own is None:
            return None
        if fallback_models is None:
            return own
        candidates = list(self._prices.values()) if len(fallback_models) == 0 else [self.price(m) for m in fallback_models]
        if any(c is None for c in candidates):
            return None
        return Price(*(max([getattr(own, f)] + [getattr(c, f) for c in candidates]) for f in ("input", "output", "cache_read",
                                                                                              "cache_write")))

    def worst_case_cost(self, model: str, input_tokens: int, output_tokens: int,
                        fallback_models: Optional[Sequence[str]] = None) -> Optional[Decimal]:
        """Upper bound for a call: every input token at the dearest input class and the full output, at the ceiling price
        of every model the call may be served by (so a refusal fallback to a dearer model cannot pass a cost limit)."""
        p = self.ceiling(model, fallback_models)
        if p is None:
            return None
        dearest_input = max(p.input, p.cache_write)
        return ((dearest_input * input_tokens + p.output * output_tokens) / MILLION).quantize(Decimal("0.000001"))

    def served_cost(self, requested: str, served: str, usage: Usage,
                    fallback_models: Optional[Sequence[str]] = None) -> tuple[Optional[Decimal], bool]:
        """
        Cost of a finished call. Priced at the model that answered; when that model has no price (an unexpected fallback
        target), priced at the ceiling the call was reserved at, never left uncounted. Returns (cost, priced_at_ceiling).
        """
        cost = self.cost(served, usage)
        if cost is not None:
            return cost, False
        ceiling = self.ceiling(requested, fallback_models)
        if ceiling is None:
            return None, False
        total = (ceiling.input * usage.input_tokens + ceiling.output * usage.output_tokens
                 + ceiling.cache_read * usage.cache_read_tokens + ceiling.cache_write * usage.cache_write_tokens)
        return (total / MILLION).quantize(Decimal("0.000001")), True
