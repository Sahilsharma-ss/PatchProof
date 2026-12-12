"""Usage limits, the guard (every scope and dimension, checked before the call) and metering. No database, no API calls."""
import unittest
from decimal import Decimal

from app.agents.core.errors import BudgetExhausted, ConfigurationError
from app.agents.llm.base import LLMUnavailable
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

    def test_repository_and_user_scopes_read_their_baseline_every_check(self):
        spent = Consumption(input_tokens=900)
        g = UsageGuard(limits(repository=LimitSet(tokens=1000), user=LimitSet(llm_calls=5)),
                       repository_baseline=lambda: spent, user_baseline=lambda: Consumption(llm_calls=4))
        g.check_llm_call(input_tokens=50, max_output_tokens=50, worst_cost=None)
        spent.input_tokens = 950                                 # another review spent in the meantime
        self.assertExhausted(lambda: g.check_llm_call(input_tokens=50, max_output_tokens=1, worst_cost=None), "repository", "tokens")
        g2 = UsageGuard(limits(user=LimitSet(llm_calls=4)), user_baseline=lambda: Consumption(llm_calls=4))
        self.assertExhausted(lambda: g2.check_llm_call(input_tokens=1, max_output_tokens=1, worst_cost=None), "user", "llm_calls")
        self.assertExhausted(g2.check_available, "user", "llm_calls")

    def test_remaining(self):
        g = UsageGuard(limits(run=LimitSet(tokens=100, cost_usd=Decimal("2"))))
        g.record_llm(input_tokens=30, output_tokens=10, cost=Decimal("0.5"), latency_ms=1)
        r = g.remaining(Scope.RUN)
        self.assertEqual((r["tokens"], r["cost_usd"], r["llm_calls"]), (60, "1.5", None))


class TestMetered(unittest.TestCase):
    def make(self, script, lim=None, prices=PRICES, model="m"):
        guard = UsageGuard(lim or limits(run=LimitSet(cost_usd=Decimal("10"))))
        rec = MemoryRecorder()
        return MeteredProvider(ScriptedProvider(script, model=model, max_tokens=1000), guard, rec, prices), guard, rec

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
