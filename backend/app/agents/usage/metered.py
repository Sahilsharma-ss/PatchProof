"""
Metering: wraps any LLMProvider so that EVERY call an agent makes is (1) checked by the UsageGuard before it is sent and
(2) recorded (in memory by the guard, durably by the recorder) after it returns. Agents receive only the metered provider,
so there is no unmetered path to the model. Tool calls go through `count_tool_calls` the same way.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Optional, Protocol, Sequence

from app.agents.core.errors import ConfigurationError
from app.agents.llm.base import LLMError, LLMProvider, LLMSession, LLMTurn, Message, ToolSpec
from app.agents.llm.pricing import PriceBook

from .guard import UsageGuard


@dataclass
class LLMCallRecord:
    seq: int
    provider: str
    requested_model: str
    turn: Optional[LLMTurn]                 # None when the call failed
    cost_usd: Optional[Decimal]
    estimated_input_tokens: int
    error_code: Optional[str] = None


class UsageRecorder(Protocol):
    def on_llm_call(self, record: LLMCallRecord) -> None: ...
    def on_tool_calls(self, n: int) -> None: ...


class MemoryRecorder:
    """Keeps records in memory: for tests and for runs that are not persisted (--no-persist)."""

    def __init__(self):
        self.llm_calls: list[LLMCallRecord] = []
        self.tool_calls = 0

    def on_llm_call(self, record: LLMCallRecord) -> None:
        self.llm_calls.append(record)

    def on_tool_calls(self, n: int) -> None:
        self.tool_calls += n


class MeteredSession(LLMSession):
    def __init__(self, owner: "MeteredProvider", inner: LLMSession):
        self._o, self._inner = owner, inner

    def estimate_next_input_tokens(self, message: Message) -> int:
        return self._inner.estimate_next_input_tokens(message)

    def send(self, message: Message, *, max_tokens: Optional[int] = None) -> LLMTurn:
        o = self._o
        mt = max_tokens or o.inner.max_tokens
        est = self._inner.estimate_next_input_tokens(message)
        o.guard.check_llm_call(input_tokens=est, max_output_tokens=mt,
                               worst_cost=o.prices.worst_case_cost(o.inner.model, est, mt))   # raises BudgetExhausted
        o.seq += 1
        try:
            turn = self._inner.send(message, max_tokens=mt)
        except LLMError as exc:
            o.recorder.on_llm_call(LLMCallRecord(o.seq, o.inner.name, o.inner.model, None, None, est, exc.code))
            raise
        cost = o.prices.cost(turn.model, turn.usage)
        o.guard.record_llm(input_tokens=turn.usage.total_input_tokens, output_tokens=turn.usage.output_tokens, cost=cost,
                           latency_ms=turn.latency_ms)
        o.recorder.on_llm_call(LLMCallRecord(o.seq, o.inner.name, o.inner.model, turn, cost, est))
        return turn


class MeteredProvider(LLMProvider):
    def __init__(self, inner: LLMProvider, guard: UsageGuard, recorder: UsageRecorder, prices: PriceBook | None = None):
        self.inner, self.guard, self.recorder = inner, guard, recorder
        self.prices = prices or PriceBook()
        self.name, self.model, self.max_tokens = inner.name, inner.model, inner.max_tokens
        self.seq = 0
        if self.prices.price(inner.model) is None and _has_cost_limit(guard):
            raise ConfigurationError(f"No price is known for model '{inner.model}', so cost limits cannot be enforced. "
                                     "Add it to PATCHPROOF_LLM_PRICING_JSON or set the cost limits to 'none'.")

    def start_session(self, *, system: str, tools: Sequence[ToolSpec] = ()) -> MeteredSession:
        return MeteredSession(self, self.inner.start_session(system=system, tools=tools))

    def count_tool_calls(self, n: int) -> None:
        """Call before executing n tool calls: checks the limits, then counts them."""
        if n <= 0:
            return
        self.guard.check_tool_calls(n)
        self.guard.record_tool_calls(n)
        self.recorder.on_tool_calls(n)


def _has_cost_limit(guard: UsageGuard) -> bool:
    lim = guard.limits
    return any(s.cost_usd is not None for s in (lim.run, lim.review, lim.repository, lim.user))
