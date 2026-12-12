"""
Rendering under a token budget, and the review orchestrator's lifecycle and status rules with the database-facing parts
(pinning, context building) replaced by stubs. Agents here are test doubles driven by ScriptedProvider: no API calls.
"""
import unittest
import uuid
from decimal import Decimal
from types import SimpleNamespace as NS
from unittest import mock

from app.agents.context.budget import ContextBudget
from app.agents.context.builder import InitialContext
from app.agents.context.pinned import Pins
from app.agents.context.render import UNTRUSTED, render_context
from app.agents.core.contracts import AgentOutcome, RunStatus
from app.agents.core.errors import ConfigurationError, StaleSnapshot
from app.agents.llm.base import LLMUnavailable
from app.agents.llm.fake import ScriptedProvider, scripted_turn
from app.agents.llm.pricing import PriceBook, _p
from app.agents.orchestration import review as orch
from app.agents.usage.limits import LimitSet, Limits
from app.retrieval.pr_schemas import ChangedFile
from app.retrieval.review_context import ReviewContext, ReviewSymbol
from app.retrieval.schemas import ParseQuality

PINS = Pins(pr_number=3, head_sha="a" * 40, base_commit_sha="b" * 40, base_generation=7)
SUMMARY = NS(files=NS(added=1, modified=1, deleted=0, effective_files=10), overrides=NS(resolutions=2, edges=0))


def bundle(n_symbols=3, source_lines=40, **kw):
    syms = [ReviewSymbol(symbol_id=f"s{i}", base_symbol_id=f"b{i}", qualified_name=f"fn{i}", symbol_type="function", path="a.py",
                         change="BODY_CHANGED", source="x = 1  # code\n" * source_lines, source_start_line=1,
                         source_end_line=source_lines, base_source="x = 0\n" * source_lines, base_source_start_line=1,
                         base_source_end_line=source_lines)
            for i in range(n_symbols)]
    return ReviewContext(pr_number=3, changed_files=[ChangedFile(path="a.py", change="MODIFIED", language="python",
                                                                 parse=ParseQuality(status="PARSED", complete=True))],
                         changed_files_total=1, changed_test_files=[], symbols=syms, symbols_total=n_symbols + kw.pop("extra", 0),
                         omitted_symbols=0, impact_nodes=[], impact_available=False, truncated=False, **kw)


def context(b, max_tokens):
    return InitialContext(pins=PINS, repository="acme/demo", summary=SUMMARY, bundle=b, budget=ContextBudget(max_tokens=max_tokens),
                          build_ms=5)


class TestRender(unittest.TestCase):
    def test_everything_fits(self):
        ctx = context(bundle(), 20_000)
        text = render_context(ctx)
        self.assertIn(UNTRUSTED, text)
        self.assertIn("Pinned: head aaaaaaaaaaaa, base bbbbbbbbbbbb (MAIN generation 7)", text)
        self.assertIn("Before (base, lines 1-40)", text)
        self.assertIn("```python", text)
        self.assertEqual((ctx.rendered_symbols, ctx.compacted_symbols, ctx.dropped_symbols), (3, [], []))
        self.assertLessEqual(ctx.tokens_estimate, 20_000)
        self.assertNotIn("## Not included", text)

    def test_budget_compacts_then_drops_and_names_what_was_cut(self):
        ctx = context(bundle(n_symbols=6, source_lines=60, extra=4), 1_200)
        text = render_context(ctx)
        self.assertLess(ctx.rendered_symbols, 6)
        self.assertTrue(ctx.compacted_symbols or ctx.dropped_symbols)
        self.assertIn("## Not included (use tools to fetch what you need)", text)
        self.assertIn("4 changed symbols were not looked up", text)
        for name in ctx.compacted_symbols + ctx.dropped_symbols:
            self.assertIn(name, text)                                  # nothing is cut silently
        self.assertTrue(ctx.stats()["truncated"])

    def test_fences_survive_backticks_in_the_code(self):
        b = bundle(n_symbols=1, source_lines=1)
        b.symbols[0].source = "s = '```'\n"
        self.assertIn("````python\ns = '```'\n````", render_context(context(b, 20_000)))


# ---------------------------------------------------------------------------------------------------- orchestrator

class EchoAgent:
    """Test double: one LLM call, then finishes; or raises / returns what it is told."""

    def __init__(self, name, *, calls=1, raise_=None, outcome=None, tools=0):
        self.name, self.prompt_version = name, "test-v1"
        self.calls, self.raise_, self.outcome, self.tools = calls, raise_, outcome, tools
        self.seen = None

    def run(self, ctx):
        self.seen = ctx
        session = ctx.llm.start_session(system="test agent")
        for i in range(self.calls):
            session.send(f"step {i}")
        if self.tools:
            ctx.llm.count_tool_calls(self.tools)
        if self.raise_:
            raise self.raise_
        return self.outcome or AgentOutcome(RunStatus.COMPLETED, summary="ok", result={"agent": self.name})


class PartialAgent(EchoAgent):
    """Keeps a partial result when the budget stops it (the contract every agent follows)."""

    def run(self, ctx):
        from app.agents.core.errors import BudgetExhausted
        notes = []
        session = ctx.llm.start_session(system="test agent")
        try:
            for i in range(10):
                session.send(f"step {i}")
                notes.append(i)
        except BudgetExhausted as e:
            return AgentOutcome(RunStatus.BUDGET_EXHAUSTED, e.reason, result={"steps": notes}, error=e.message)
        return AgentOutcome(RunStatus.COMPLETED, result={"steps": notes})


def unlimited(**kw):
    none = LimitSet()
    return Limits(**{**dict(run=none, review=none, repository=none, user=none), **kw})


class OrchestratorCase(unittest.TestCase):
    def setUp(self):
        self.pinned = NS(pins=PINS, access=None)
        p1 = mock.patch.object(orch.PinnedPr, "pin", side_effect=lambda *a, **k: self.pinned)
        p2 = mock.patch.object(orch, "build_initial_context", side_effect=lambda pinned, budget: context(bundle(), 20_000))
        self.pin, self.build = p1.start(), p2.start()
        self.addCleanup(mock.patch.stopall)
        self.access = NS(repo_id=uuid.uuid4())

    def run_review(self, agents, script, limits=None, store=None):
        provider = ScriptedProvider(script, model="m", max_tokens=100)
        o = orch.ReviewOrchestrator(provider=provider, limits=limits or unlimited(), store=store,
                                    prices=PriceBook({"m": _p(1, 2)}))
        return o.run(self.access, 3, agents, trigger="TEST"), provider


class TestOrchestrator(OrchestratorCase):
    def test_context_only_review_completes_without_llm_calls(self):
        result, provider = self.run_review([], [])
        self.assertEqual(result.status, RunStatus.COMPLETED)
        self.assertEqual(result.context.stats()["symbols_looked_up"], 3)
        self.assertEqual(provider.requests, [])
        self.assertFalse(result.persisted)

    def test_agents_run_in_order_share_context_and_see_prior_outcomes(self):
        a, b = EchoAgent("LOGIC"), EchoAgent("SECOND")
        result, provider = self.run_review([a, b], [scripted_turn("x", input_tokens=10, output_tokens=5)] * 2)
        self.assertEqual(result.status, RunStatus.COMPLETED)
        self.assertIs(a.seen.initial_context, b.seen.initial_context)          # built once per review
        self.assertEqual(self.build.call_count, 1)
        self.assertEqual(list(b.seen.prior), ["LOGIC"])
        self.assertEqual((result.usage.llm_calls, result.usage.tokens), (2, 30))

    def test_run_budget_stops_one_agent_and_keeps_its_partial_result(self):
        lim = unlimited(run=LimitSet(llm_calls=2))
        result, _ = self.run_review([PartialAgent("LOGIC"), EchoAgent("NEXT")], [scripted_turn("x")] * 5, limits=lim)
        logic = result.outcomes["LOGIC"]
        self.assertEqual((logic.status, logic.reason, logic.result), (RunStatus.BUDGET_EXHAUSTED, "RUN_LLM_CALLS", {"steps": [0, 1]}))
        self.assertEqual(result.outcomes["NEXT"].status, RunStatus.COMPLETED)   # a run-scope stop does not stop the review
        self.assertEqual((result.status, result.reason), (RunStatus.BUDGET_EXHAUSTED, "RUN_LLM_CALLS"))

    def test_review_budget_stops_the_remaining_agents(self):
        lim = unlimited(review=LimitSet(llm_calls=1))
        result, _ = self.run_review([EchoAgent("A", calls=1), EchoAgent("B"), EchoAgent("C")], [scripted_turn("x")] * 3, limits=lim)
        self.assertEqual(result.outcomes["B"].status, RunStatus.BUDGET_EXHAUSTED)
        self.assertEqual(result.skipped_agents, ["C"])
        self.assertEqual((result.status, result.reason), (RunStatus.BUDGET_EXHAUSTED, "REVIEW_LLM_CALLS"))

    def test_tool_call_budget(self):
        result, _ = self.run_review([EchoAgent("A", tools=5)], [scripted_turn("x")], limits=unlimited(run=LimitSet(tool_calls=4)))
        self.assertEqual(result.outcomes["A"].reason, "RUN_TOOL_CALLS")

    def test_llm_errors_and_crashes_fail_the_run_not_the_review_loop(self):
        result, _ = self.run_review([EchoAgent("A"), EchoAgent("B", raise_=RuntimeError("bug")), EchoAgent("C")],
                                    [LLMUnavailable("down"), scripted_turn("x"), scripted_turn("y")])
        self.assertEqual([result.outcomes[n].reason for n in "ABC"], ["LLM_UNAVAILABLE", "INTERNAL_ERROR", None])
        self.assertEqual(result.outcomes["C"].status, RunStatus.COMPLETED)
        self.assertEqual(result.status, RunStatus.INCOMPLETE)

    def test_all_failed_is_failed(self):
        result, _ = self.run_review([EchoAgent("A")], [LLMUnavailable("down")])
        self.assertEqual((result.status, result.reason), (RunStatus.FAILED, "LLM_UNAVAILABLE"))

    def test_stale_snapshot_during_an_agent_stops_the_review(self):
        result, _ = self.run_review([EchoAgent("A", raise_=StaleSnapshot("moved")), EchoAgent("B")], [scripted_turn("x")] * 2)
        self.assertEqual((result.status, result.reason, result.skipped_agents), (RunStatus.INCOMPLETE, "STALE_SNAPSHOT", ["B"]))

    def test_stale_at_pin_time(self):
        self.pin.side_effect = StaleSnapshot("no layer")
        result, _ = self.run_review([EchoAgent("A")], [])
        self.assertEqual((result.status, result.reason, result.context), (RunStatus.INCOMPLETE, "STALE_SNAPSHOT", None))

    def test_database_error_while_building_context_fails_the_review(self):
        from sqlalchemy.exc import OperationalError
        self.build.side_effect = OperationalError("SELECT 1", {}, Exception("SSL connection has been closed unexpectedly"))
        result, _ = self.run_review([EchoAgent("A")], [])
        self.assertEqual((result.status, result.reason), (RunStatus.FAILED, "DATABASE_ERROR"))
        self.assertIn("SSL connection", result.error)

    def test_invalid_outcome_is_a_failure(self):
        result, _ = self.run_review([EchoAgent("A", outcome="done")], [scripted_turn("x")])
        self.assertEqual(result.outcomes["A"].reason, "INVALID_OUTCOME")

    def test_guards(self):
        with self.assertRaises(ConfigurationError):
            orch.ReviewOrchestrator(limits=unlimited()).run(self.access, 3, [EchoAgent("A")])
        with self.assertRaises(ValueError):
            self.run_review([EchoAgent("A"), EchoAgent("A")], [])
        with self.assertRaises(ValueError):
            orch.ReviewOrchestrator(limits=unlimited()).run(self.access, 3, [], trigger="CRON")

    def test_repository_window_already_used_up_refuses_before_pinning(self):
        from app.agents.core.errors import BudgetExhausted
        store = mock.Mock()
        store.create_review.return_value = uuid.uuid4()
        budget = mock.Mock()
        budget.check_available.side_effect = BudgetExhausted("repository", "cost_usd", limit=25, consumed=30, requested=0)
        with mock.patch.object(orch, "DbBudget", return_value=budget):
            result, _ = self.run_review([EchoAgent("A")], [], limits=unlimited(repository=LimitSet(cost_usd=Decimal("25"))),
                                        store=store)
        self.assertEqual((result.status, result.reason), (RunStatus.BUDGET_EXHAUSTED, "REPOSITORY_COST_USD"))
        self.pin.assert_not_called()
        store.finish_review.assert_called_once()

    def test_a_failing_bookkeeping_write_does_not_replace_the_outcome(self):
        store = mock.Mock()
        store.create_review.return_value = uuid.uuid4()
        store.create_run.return_value = uuid.uuid4()
        store.set_context_stats.side_effect = RuntimeError("db hiccup")
        with mock.patch.object(orch, "DbBudget"):
            result, _ = self.run_review([EchoAgent("A")], [scripted_turn("x")], store=store)
        self.assertEqual(result.status, RunStatus.COMPLETED)
        self.assertTrue(result.persisted)
