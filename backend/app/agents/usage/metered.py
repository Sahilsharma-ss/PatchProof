"""
Metering: wraps any LLMProvider so that EVERY call an agent makes is, in order,
  1. checked against the run / review limits (UsageGuard, in memory),
  2. reserved against the repository / user limits at its worst case (usage.ledger.DbBudget, atomic, when persisted),
  3. sent,
  4. reconciled: the actual usage is recorded and the reservation removed in one transaction (or released for a failed call).
Agents receive only the metered provider, so there is no unmetered path to the model. Tool calls go through
`count_tool_calls` the same way. Costs are priced at the model that answered; the worst case is priced at the dearest model
a refusal fallback may route to, so a fallback cannot pass a cost limit.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Callable, Optional, Protocol, Sequence

from app.agents.core.errors import ConfigurationError, RunCancelled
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
    reserved_cost_usd: Optional[Decimal] = None   # the worst case the call was allowed at
    priced_at_ceiling: bool = False               # the model that answered had no price: billed at the reserved ceiling


class UsageRecorder(Protocol):
    def on_llm_call(self, record: LLMCallRecord, reservation=None) -> None: ...   # also settles / releases the reservation
    def on_tool_calls(self, n: int) -> None: ...
    def on_tool_trace(self, rows: list[dict]) -> None: ...                         # one turn's tool calls (agent_tool_calls)


class SharedBudget(Protocol):
    def reserve_llm(self, *, tokens: int, cost: Decimal): ...
    def reserve_tool_calls(self, n: int) -> None: ...


class MemoryRecorder:
    """Keeps records in memory: for tests and for runs that are not persisted (--no-persist)."""

    def __init__(self):
        self.llm_calls: list[LLMCallRecord] = []
        self.tool_calls = 0
        self.tool_trace: list[dict] = []

    def on_tool_trace(self, rows: list[dict]) -> None:
        self.tool_trace.extend(rows)

    def on_llm_call(self, record: LLMCallRecord, reservation=None) -> None:
        self.llm_calls.append(record)

    def on_tool_calls(self, n: int) -> None:
        self.tool_calls += n


class MeteredSession(LLMSession):
    def __init__(self, owner: "MeteredProvider", inner: LLMSession):
        self._o, self._inner = owner, inner

    def estimate_next_input_tokens(self, message: Message) -> int:
        return self._inner.estimate_next_input_tokens(message)

    def send(self, message: Message, *, max_tokens: Optional[int] = None, note: Optional[str] = None) -> LLMTurn:
        o = self._o
        o.check_cancelled()                                  # before anything is reserved or sent (docs/33)
        mt = max_tokens or o.inner.max_tokens
        est = self._inner.estimate_next_input_tokens(message) + (len(note) // 3 if note else 0)
        worst = o.prices.worst_case_cost(o.inner.model, est, mt, o.fallback_models)
        o.guard.check_llm_call(input_tokens=est, max_output_tokens=mt, worst_cost=worst)      # run / review: raises BudgetExhausted
        t0 = time.monotonic()
        reservation = o.budget.reserve_llm(tokens=est + mt, cost=worst or Decimal(0)) if o.budget else None   # repo / user
        o.add_time("llm_reserve_ms", t0)
        o.seq += 1
        record = LLMCallRecord(o.seq, o.inner.name, o.inner.model, None, None, est, reserved_cost_usd=worst)
        try:
            turn = self._inner.send(message, max_tokens=mt, note=note)
        except LLMError as exc:
            record.error_code = exc.code
            t0 = time.monotonic()
            o.recorder.on_llm_call(record, reservation)
            o.add_time("llm_record_ms", t0)
            raise
        except BaseException:
            record.error_code = "CLIENT_ERROR"          # not the provider's: still release what was reserved
            o.recorder.on_llm_call(record, reservation)
            raise
        cost, at_ceiling = o.prices.served_cost(o.inner.model, turn.model, turn.usage, o.fallback_models)
        o.guard.record_llm(input_tokens=turn.usage.total_input_tokens, output_tokens=turn.usage.output_tokens, cost=cost,
                           latency_ms=turn.latency_ms)
        record.turn, record.cost_usd, record.priced_at_ceiling = turn, cost, at_ceiling
        t0 = time.monotonic()
        o.recorder.on_llm_call(record, reservation)
        o.add_time("llm_record_ms", t0)
        return turn


class MeteredProvider(LLMProvider):
    def __init__(self, inner: LLMProvider, guard: UsageGuard, recorder: UsageRecorder, prices: PriceBook | None = None,
                 budget: Optional[SharedBudget] = None, cancel: Optional[Callable[[], Optional[str]]] = None):
        self.inner, self.guard, self.recorder, self.budget = inner, guard, recorder, budget
        self.cancel = cancel                                 # -> a reason (e.g. LEASE_LOST) when the run must stop; None: go on
        self.prices = prices or PriceBook()
        self.name, self.model, self.max_tokens = inner.name, inner.model, inner.max_tokens
        self.fallback_models = getattr(inner, "fallback_models", None)
        self.seq = 0
        self.timing: dict[str, int] = {}                     # ms spent in metering itself, by step (docs/34)
        if self.prices.ceiling(inner.model, self.fallback_models) is None and _has_cost_limit(guard):
            raise ConfigurationError(f"No price is known for model '{inner.model}' or a fallback it may use "
                                     f"({self.fallback_models}), so cost limits cannot be enforced. Add it to "
                                     "PATCHPROOF_LLM_PRICING_JSON or set the cost limits to 'none'.")

    def add_time(self, key: str, since: float) -> None:
        self.timing[key] = self.timing.get(key, 0) + int((time.monotonic() - since) * 1000)

    def check_cancelled(self) -> None:
        """Raise RunCancelled when the cancel check says the run must stop (a review job that lost its lease)."""
        reason = self.cancel() if self.cancel is not None else None
        if reason:
            raise RunCancelled(reason)

    def start_session(self, *, system: str, tools: Sequence[ToolSpec] = ()) -> MeteredSession:
        return MeteredSession(self, self.inner.start_session(system=system, tools=tools))

    def record_tool_trace(self, rows: list[dict]) -> None:
        t0 = time.monotonic()
        self.recorder.on_tool_trace(rows)
        self.add_time("tool_trace_record_ms", t0)

    def count_tool_calls(self, n: int) -> None:
        """Call before executing n tool calls: checks the limits, then counts them."""
        if n <= 0:
            return
        self.check_cancelled()
        self.guard.check_tool_calls(n)
        t0 = time.monotonic()
        if self.budget is not None:
            self.budget.reserve_tool_calls(n)          # checked and counted atomically against repository / user limits
        else:
            self.recorder.on_tool_calls(n)
        self.add_time("tool_reserve_ms", t0)
        self.guard.record_tool_calls(n)


def _has_cost_limit(guard: UsageGuard) -> bool:
    lim = guard.limits
    return any(s.cost_usd is not None for s in (lim.run, lim.review, lim.repository, lim.user))
