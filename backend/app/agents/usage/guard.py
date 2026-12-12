"""
UsageGuard: the single place that decides whether the next LLM call or tool call may happen.

Checks happen BEFORE the call, against a worst case:
  * tokens:   consumed + estimated input of the next call + its max_tokens;
  * cost:     consumed + worst-case cost of the next call (all input at the dearest input price, full max_tokens output);
  * calls:    consumed + 1 (LLM) or + n (tools);
  * seconds:  elapsed wall-clock time of the run / review.
So a limit is not exceeded by a call that was allowed, except by the error of the input estimate. One known exception: when a
refusal fallback routes a call to a dearer model, that one call is priced at the model that answered (recorded exactly) but
was checked at the configured model's price.

The repository and user scopes include what OTHER reviews spent in the current window: `baseline` callbacks read it from the
database before every LLM call, so two reviews running at the same time see each other (up to the check-then-call race, which
can let both make one more call).
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Callable, Optional

from app.agents.core.errors import BudgetExhausted

from .limits import LimitSet, Limits, Scope


@dataclass
class Consumption:
    input_tokens: int = 0                    # uncached + cache read + cache write
    output_tokens: int = 0
    cost_usd: Decimal = field(default_factory=lambda: Decimal(0))
    cost_unknown_calls: int = 0              # calls whose model had no price: their cost is not in cost_usd
    llm_calls: int = 0
    tool_calls: int = 0
    llm_latency_ms: int = 0

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def add(self, other: "Consumption") -> "Consumption":
        """In place (the review counters are one object shared by the guards of all agents of a review). Returns self."""
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cost_usd += other.cost_usd
        self.cost_unknown_calls += other.cost_unknown_calls
        self.llm_calls += other.llm_calls
        self.tool_calls += other.tool_calls
        self.llm_latency_ms += other.llm_latency_ms
        return self

    def as_dict(self) -> dict:
        return {"tokens": self.tokens, "input_tokens": self.input_tokens, "output_tokens": self.output_tokens,
                "cost_usd": str(self.cost_usd), "cost_unknown_calls": self.cost_unknown_calls, "llm_calls": self.llm_calls,
                "tool_calls": self.tool_calls, "llm_latency_ms": self.llm_latency_ms}


Baseline = Callable[[], Consumption]          # what the scope consumed in the window outside this guard (read from the DB)


class UsageGuard:
    def __init__(self, limits: Limits, *, review: Optional[Consumption] = None, review_started: Optional[float] = None,
                 repository_baseline: Optional[Baseline] = None, user_baseline: Optional[Baseline] = None,
                 clock: Callable[[], float] = time.monotonic):
        self.limits = limits
        self._clock = clock
        self.run = Consumption()
        self.review = review if review is not None else Consumption()
        now = clock()
        self._run_started = now
        self._review_started = review_started if review_started is not None else now
        self._repo_baseline = repository_baseline
        self._user_baseline = user_baseline

    def for_run(self) -> "UsageGuard":
        """A guard for the next agent of the same review: fresh run counters, shared review counters and clocks."""
        return UsageGuard(self.limits, review=self.review, review_started=self._review_started,
                          repository_baseline=self._repo_baseline, user_baseline=self._user_baseline, clock=self._clock)

    # ------------------------------------------------------------------ state

    def elapsed(self, scope: Scope) -> float:
        start = self._run_started if scope == Scope.RUN else self._review_started
        return self._clock() - start

    def consumed(self, scope: Scope) -> Optional[Consumption]:
        if scope == Scope.RUN:
            return self.run
        if scope == Scope.REVIEW:
            return self.review
        baseline = self._repo_baseline if scope == Scope.REPOSITORY else self._user_baseline
        return baseline() if baseline else None     # the baseline already includes this review's recorded calls

    # ------------------------------------------------------------------ checks

    def _check(self, scope: Scope, ls: LimitSet, c: Consumption, *, tokens=0, cost=Decimal(0), llm_calls=0, tool_calls=0):
        if ls.tokens is not None and c.tokens + tokens > ls.tokens:
            raise BudgetExhausted(scope.value, "tokens", limit=ls.tokens, consumed=c.tokens, requested=tokens)
        if ls.cost_usd is not None and cost is not None and c.cost_usd + cost > ls.cost_usd:
            raise BudgetExhausted(scope.value, "cost_usd", limit=ls.cost_usd, consumed=c.cost_usd, requested=cost)
        if ls.llm_calls is not None and c.llm_calls + llm_calls > ls.llm_calls:
            raise BudgetExhausted(scope.value, "llm_calls", limit=ls.llm_calls, consumed=c.llm_calls, requested=llm_calls)
        if ls.tool_calls is not None and c.tool_calls + tool_calls > ls.tool_calls:
            raise BudgetExhausted(scope.value, "tool_calls", limit=ls.tool_calls, consumed=c.tool_calls, requested=tool_calls)

    def check_time(self) -> None:
        for scope in (Scope.RUN, Scope.REVIEW):
            ls = self.limits.for_scope(scope)
            if ls.seconds is not None and self.elapsed(scope) >= ls.seconds:
                raise BudgetExhausted(scope.value, "seconds", limit=ls.seconds, consumed=round(self.elapsed(scope), 1), requested=0)

    def check_llm_call(self, *, input_tokens: int, max_output_tokens: int, worst_cost: Optional[Decimal]) -> None:
        self.check_time()
        tokens = input_tokens + max_output_tokens
        for scope in Scope:
            c = self.consumed(scope)
            if c is not None:
                self._check(scope, self.limits.for_scope(scope), c, tokens=tokens, cost=worst_cost, llm_calls=1)

    def check_tool_calls(self, n: int) -> None:
        self.check_time()
        for scope in Scope:
            c = self.consumed(scope)
            if c is not None:
                self._check(scope, self.limits.for_scope(scope), c, tool_calls=n)

    # ------------------------------------------------------------------ recording (in memory; persistence is the recorder's)

    def record_llm(self, *, input_tokens: int, output_tokens: int, cost: Optional[Decimal], latency_ms: int) -> None:
        delta = Consumption(input_tokens=input_tokens, output_tokens=output_tokens, cost_usd=cost or Decimal(0),
                            cost_unknown_calls=0 if cost is not None else 1, llm_calls=1, llm_latency_ms=latency_ms)
        self.run.add(delta)
        self.review.add(delta)

    def record_tool_calls(self, n: int) -> None:
        delta = Consumption(tool_calls=n)
        self.run.add(delta)
        self.review.add(delta)

    def check_available(self) -> None:
        """Before a review starts: refuse at once if the repository or user window is already used up (no work is wasted)."""
        for scope in (Scope.REPOSITORY, Scope.USER):
            c = self.consumed(scope)
            if c is None:
                continue
            ls = self.limits.for_scope(scope)
            for dim, used, limit in (("tokens", c.tokens, ls.tokens), ("cost_usd", c.cost_usd, ls.cost_usd),
                                     ("llm_calls", c.llm_calls, ls.llm_calls), ("tool_calls", c.tool_calls, ls.tool_calls)):
                if limit is not None and used >= limit:
                    raise BudgetExhausted(scope.value, dim, limit=limit, consumed=used, requested=0)

    def remaining(self, scope: Scope) -> Optional[dict]:
        c = self.consumed(scope)
        if c is None:
            return None
        return remaining(self.limits.for_scope(scope), c, elapsed=self.elapsed(scope) if scope in (Scope.RUN, Scope.REVIEW) else None)


def remaining(ls: LimitSet, c: Consumption, *, elapsed: Optional[float] = None) -> dict:
    def left(limit, used):
        return None if limit is None else max(limit - used, 0)
    out = {"tokens": left(ls.tokens, c.tokens), "cost_usd": None if ls.cost_usd is None else str(max(ls.cost_usd - c.cost_usd, Decimal(0))),
           "llm_calls": left(ls.llm_calls, c.llm_calls), "tool_calls": left(ls.tool_calls, c.tool_calls)}
    if elapsed is not None:
        out["seconds"] = None if ls.seconds is None else max(round(ls.seconds - elapsed, 1), 0)
    return out
