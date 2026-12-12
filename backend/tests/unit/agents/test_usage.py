"""Usage limits, the guard (every scope and dimension, checked before the call) and metering. No database, no API calls."""
import unittest
from decimal import Decimal

from app.agents.core.errors import BudgetExhausted, ConfigurationError
from app.agents.llm.base import LLMUnavailable, Usage
from app.agents.llm.fake import ScriptedProvider, scripted_turn
from app.agents.llm.pricing import PriceBook, _p
from app.agents.usage.guard import Consumption, UsageGuard
from app.agents.usage.limits import DEFAULTS, LimitSet, Limits, Scope, load_limits, window_start
from app.agents.usage.metered import MemoryRecorder, MeteredProvider

PRICES = PriceBook({"m": _p(1, 2, 0.1, 1.25)})          # $1 / $2 per MTok


def limits(**scopes):
    none = LimitSet()
    base = dict(run=none, review=none, repository=none, user=none)
    base.update(scopes)
    return Limits(**base)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class TestLimits(unittest.TestCase):
    def test_defaults_and_overrides(self):
        lim = load_limits({})
        self.assertEqual(lim.run, DEFAULTS[Scope.RUN])
        lim = load_limits({"PATCHPROOF_LIMIT_RUN_COST_USD": "1.50", "PATCHPROOF_LIMIT_REPOSITORY_TOKENS": "none",
                           "PATCHPROOF_USAGE_WINDOW": "month"})
        self.assertEqual(lim.run.cost_usd, Decimal("1.50"))
        self.assertIsNone(lim.repository.tokens)
        self.assertEqual(lim.window, "month")

    def test_invalid_values_are_refused(self):
        for env in ({"PATCHPROOF_LIMIT_RUN_TOKENS": "0"}, {"PATCHPROOF_LIMIT_RUN_TOKENS": "-5"},
                    {"PATCHPROOF_LIMIT_RUN_TOKENS": "lots"}, {"PATCHPROOF_LIMIT_USER_SECONDS": "60"},
                    {"PATCHPROOF_USAGE_WINDOW": "week"}):
            with self.assertRaises(ConfigurationError, msg=env):
                load_limits(env)

    def test_window_start(self):
        from datetime import datetime, timezone
        now = datetime(2026, 12, 12, 15, 30, tzinfo=timezone.utc)
        self.assertEqual(window_start("day", now), datetime(2026, 12, 12, tzinfo=timezone.utc))
        self.assertEqual(window_start("month", now), datetime(2026, 12, 1, tzinfo=timezone.utc))


class TestGuard(unittest.TestCase):
    def assertExhausted(self, fn, scope, dimension):
        with self.assertRaises(BudgetExhausted) as cm:
            fn()
        self.assertEqual((cm.exception.scope, cm.exception.dimension), (scope, dimension))
        self.assertEqual(cm.exception.reason, f"{scope.upper()}_{dimension.upper()}")

    def test_each_dimension_is_checked_before_the_call_against_the_worst_case(self):
        g = UsageGuard(limits(run=LimitSet(tokens=1000)))
        g.check_llm_call(input_tokens=500, max_output_tokens=500, worst_cost=None)       # exactly at the limit is allowed
        self.assertExhausted(lambda: g.check_llm_call(input_tokens=501, max_output_tokens=500, worst_cost=None), "run", "tokens")

        g = UsageGuard(limits(run=LimitSet(cost_usd=Decimal("1.00"))))
        g.record_llm(input_tokens=1, output_tokens=1, cost=Decimal("0.90"), latency_ms=1)
        self.assertExhausted(lambda: g.check_llm_call(input_tokens=1, max_output_tokens=1, worst_cost=Decimal("0.11")), "run", "cost_usd")

        g = UsageGuard(limits(run=LimitSet(llm_calls=2)))
        for _ in range(2):
            g.check_llm_call(input_tokens=1, max_output_tokens=1, worst_cost=None)
            g.record_llm(input_tokens=1, output_tokens=1, cost=None, latency_ms=1)
        self.assertExhausted(lambda: g.check_llm_call(input_tokens=1, max_output_tokens=1, worst_cost=None), "run", "llm_calls")

        g = UsageGuard(limits(run=LimitSet(tool_calls=3)))
        g.check_tool_calls(3)
        g.record_tool_calls(3)
        self.assertExhausted(lambda: g.check_tool_calls(1), "run", "tool_calls")

    def test_time_limits_for_run_and_review(self):
        clock = Clock()
        g = UsageGuard(limits(run=LimitSet(seconds=10), review=LimitSet(seconds=15)), clock=clock)
        clock.t += 9
        g.check_time()
        clock.t += 1
        self.assertExhausted(g.check_time, "run", "seconds")
        second = g.for_run()                                     # a new run has a new run clock but the same review clock
        second.check_time()
        clock.t += 5
        self.assertExhausted(second.check_time, "review", "seconds")

    def test_review_counters_are_shared_by_the_runs_of_a_review(self):
        g = UsageGuard(limits(review=LimitSet(tokens=100)))
        a = g.for_run()
        a.record_llm(input_tokens=60, output_tokens=20, cost=None, latency_ms=1)
        b = g.for_run()
        self.assertEqual((b.run.tokens, b.review.tokens), (0, 80))
        self.assertExhausted(lambda: b.check_llm_call(input_tokens=10, max_output_tokens=11, worst_cost=None), "review", "tokens")

    def test_shared_scopes_are_not_the_guards(self):
        g = UsageGuard(limits(repository=LimitSet(tokens=1), user=LimitSet(llm_calls=1)))
        g.check_llm_call(input_tokens=500, max_output_tokens=500, worst_cost=None)   # enforced by usage.ledger instead
        self.assertIsNone(g.consumed(Scope.REPOSITORY))

    def test_remaining(self):
        g = UsageGuard(limits(run=LimitSet(tokens=100, cost_usd=Decimal("2"))))
        g.record_llm(input_tokens=30, output_tokens=10, cost=Decimal("0.5"), latency_ms=1)
        r = g.remaining(Scope.RUN)
        self.assertEqual((r["tokens"], r["cost_usd"], r["llm_calls"]), (60, "1.5", None))


class FakeBudget:
    """Stands in for usage.ledger.DbBudget: records reservations, refuses past `cap` reserved cost."""

    def __init__(self, cap=None):
        self.cap, self.reserved, self.tools, self.n = cap, [], 0, 0

    def reserve_llm(self, *, tokens, cost):
        if self.cap is not None and sum(c for _, c in self.reserved) + cost > self.cap:
            raise BudgetExhausted("repository", "cost_usd", limit=self.cap, consumed=0, requested=cost)
        self.n += 1
        self.reserved.append((tokens, cost))
        return f"res-{self.n}"

    def reserve_tool_calls(self, n):
        self.tools += n


class SettlingRecorder(MemoryRecorder):
    def __init__(self):
        super().__init__()
        self.settled = []

    def on_llm_call(self, record, reservation=None):
        super().on_llm_call(record, reservation)
        self.settled.append(reservation)


class TestMetered(unittest.TestCase):
    def make(self, script, lim=None, prices=PRICES, model="m", budget=None, fallback_models=None):
        guard = UsageGuard(lim or limits(run=LimitSet(cost_usd=Decimal("10"))))
        rec = SettlingRecorder()
        inner = ScriptedProvider(script, model=model, max_tokens=1000, fallback_models=fallback_models)
        return MeteredProvider(inner, guard, rec, prices, budget=budget), guard, rec

    def test_each_call_reserves_its_worst_case_and_is_settled_with_that_reservation(self):
        budget = FakeBudget()
        llm, guard, rec = self.make([scripted_turn("a", model="m"), LLMUnavailable("down")], budget=budget)
        s = llm.start_session(system="s")
        s.send("hi")
        with self.assertRaises(LLMUnavailable):
            s.send("again")
        self.assertEqual(rec.settled, ["res-1", "res-2"])              # the failed call releases its reservation too
        tokens, cost = budget.reserved[0]
        self.assertGreaterEqual(tokens, 1000)                          # estimated input + max_tokens
        self.assertEqual(cost, rec.llm_calls[0].reserved_cost_usd)
        self.assertGreater(cost, rec.llm_calls[0].cost_usd)            # the worst case covers the actual cost

    def test_a_refused_reservation_means_no_call(self):
        llm, _, rec = self.make([scripted_turn("a")], budget=FakeBudget(cap=Decimal("0.000001")))
        with self.assertRaises(BudgetExhausted):
            llm.start_session(system="s").send("hi")
        self.assertEqual((llm.inner.requests, rec.llm_calls), ([], []))

    def test_tool_calls_go_through_the_shared_budget_when_there_is_one(self):
        budget = FakeBudget()
        llm, guard, rec = self.make([], budget=budget)
        llm.count_tool_calls(3)
        self.assertEqual((budget.tools, rec.tool_calls, guard.run.tool_calls), (3, 0, 3))


    def test_every_call_is_checked_priced_and_recorded(self):
        llm, guard, rec = self.make([scripted_turn("a", input_tokens=1_000, output_tokens=500, cache_read_tokens=2_000, model="m")])
        llm.start_session(system="s").send("hi")
        self.assertEqual(len(rec.llm_calls), 1)
        r = rec.llm_calls[0]
        self.assertEqual((r.seq, r.requested_model, r.error_code), (1, "m", None))
        self.assertEqual(r.cost_usd, Decimal("0.002200"))       # 1000*1 + 500*2 + 2000*0.1, per million
        self.assertEqual((guard.run.input_tokens, guard.run.output_tokens, guard.run.llm_calls), (3_000, 500, 1))

    def test_a_refused_call_is_never_sent(self):
        llm, guard, rec = self.make([scripted_turn("a")], lim=limits(run=LimitSet(tokens=500)))
        with self.assertRaises(BudgetExhausted):
            llm.start_session(system="s").send("hi")             # max_tokens 1000 alone exceeds 500
        self.assertEqual((llm.inner.requests, rec.llm_calls), ([], []))

    def test_failed_calls_are_recorded_without_usage(self):
        llm, guard, rec = self.make([LLMUnavailable("down")])
        with self.assertRaises(LLMUnavailable):
            llm.start_session(system="s").send("hi")
        self.assertEqual((rec.llm_calls[0].error_code, rec.llm_calls[0].turn, guard.run.llm_calls), ("LLM_UNAVAILABLE", None, 0))

    def test_unknown_price_with_a_cost_limit_is_refused_up_front(self):
        with self.assertRaises(ConfigurationError):
            self.make([], model="unpriced")
        llm, guard, rec = self.make([scripted_turn("a", model="unpriced")], lim=limits(run=LimitSet(tokens=10_000)), model="unpriced")
        llm.start_session(system="s").send("hi")
        self.assertIsNone(rec.llm_calls[0].cost_usd)
        self.assertEqual(guard.run.cost_unknown_calls, 1)

    def test_tool_calls_are_checked_and_counted(self):
        llm, guard, rec = self.make([], lim=limits(run=LimitSet(tool_calls=2)), prices=PriceBook({"m": _p(1, 2)}))
        llm.count_tool_calls(2)
        with self.assertRaises(BudgetExhausted):
            llm.count_tool_calls(1)
        self.assertEqual((guard.run.tool_calls, rec.tool_calls), (2, 2))


class TestReportsWithoutTables(unittest.TestCase):
    """On a database without migration 0015 (the live one until it is approved) reports say so instead of failing."""

    def test_every_report_is_unavailable(self):
        from unittest import mock

        from app.agents.usage import reports
        db = mock.Mock()
        db.execute.return_value.scalar.return_value = False                # to_regclass(...) IS NOT NULL -> false
        for out in (reports.repository_usage(db, "r", load_limits({})), reports.user_usage(db, "u", load_limits({})),
                    reports.list_reviews(db, "r")):
            self.assertFalse(out["available"])
            self.assertIn("0015", out["detail"])
        self.assertEqual(db.execute.call_count, 3)                         # nothing but the existence check was queried


class TestFallbackPricing(unittest.TestCase):
    BOOK = PriceBook({"cheap": _p(1, 2), "dear": _p(10, 50)})

    def test_worst_case_is_priced_at_the_dearest_possible_fallback(self):
        own = self.BOOK.worst_case_cost("cheap", 1_000_000, 1_000_000)
        named = self.BOOK.worst_case_cost("cheap", 1_000_000, 1_000_000, ("dear",))
        server = self.BOOK.worst_case_cost("cheap", 1_000_000, 1_000_000, ())
        self.assertEqual(own, Decimal("3.25"))                         # 1.25 (cache write) + 2
        self.assertEqual(named, server)
        self.assertEqual(named, Decimal("62.5"))                       # 12.5 + 50

    def test_an_unpriced_named_fallback_cannot_be_used_with_a_cost_limit(self):
        self.assertIsNone(self.BOOK.ceiling("cheap", ("mystery",)))
        guard = UsageGuard(limits(run=LimitSet(cost_usd=Decimal("1"))))
        with self.assertRaises(ConfigurationError):
            MeteredProvider(ScriptedProvider([], model="cheap", fallback_models=("mystery",)), guard, MemoryRecorder(), self.BOOK)

    def test_a_call_answered_by_a_dearer_fallback_is_checked_and_billed_at_that_price(self):
        guard = UsageGuard(limits(run=LimitSet(cost_usd=Decimal("0.05"))))
        rec = MemoryRecorder()
        llm = MeteredProvider(ScriptedProvider([scripted_turn("a", input_tokens=1000, output_tokens=500, model="dear")] * 3,
                                               model="cheap", max_tokens=500, fallback_models=()), guard, rec, self.BOOK)
        s = llm.start_session(system="s")
        s.send("hi")
        self.assertEqual(rec.llm_calls[0].cost_usd, Decimal("0.035000"))   # 1000 x $10 + 500 x $50, per million
        with self.assertRaises(BudgetExhausted):                       # $0.035 + worst case at the "dear" price > $0.05
            s.send("again")
        self.assertLessEqual(guard.run.cost_usd, Decimal("0.05"))

    def test_an_unpriced_served_model_is_billed_at_the_ceiling_not_ignored(self):
        cost, at_ceiling = self.BOOK.served_cost("cheap", "unknown-model", Usage(1_000_000, 0), ())
        self.assertEqual((cost, at_ceiling), (Decimal("10"), True))
