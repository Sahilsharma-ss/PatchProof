"""
Review jobs without a database (docs/33): the cancel check in metering and in the orchestrator, review-job settings and worker
kinds. Agents are the orchestrator test doubles driven by ScriptedProvider: no API calls.
"""
import unittest

from app.agents.core.contracts import RunStatus
from app.agents.core.errors import ConfigurationError, RunCancelled
from app.agents.llm.fake import ScriptedProvider, scripted_turn
from app.agents.llm.pricing import PriceBook, _p
from app.agents.orchestration import jobs
from app.agents.orchestration import review as orch
from app.agents.usage.guard import UsageGuard
from app.agents.usage.metered import MemoryRecorder, MeteredProvider
from app.indexing import queue
from app.indexing.worker import parse_kinds
from tests.unit.agents.test_context_and_orchestration import EchoAgent, OrchestratorCase, unlimited


class TestMeteredCancel(unittest.TestCase):
    def provider(self, cancel):
        inner = ScriptedProvider([scripted_turn("x", model="m")] * 3, model="m", max_tokens=100)
        guard = UsageGuard(unlimited()).for_run()
        return inner, MeteredProvider(inner, guard, MemoryRecorder(), PriceBook({"m": _p(1, 2)}), cancel=cancel)

    def test_no_cancel_check_changes_nothing(self):
        inner, llm = self.provider(None)
        llm.start_session(system="s").send("hi")
        llm.count_tool_calls(2)
        self.assertEqual(len(inner.requests), 1)

    def test_a_cancelled_run_sends_nothing_and_runs_no_tools(self):
        flag = {"why": None}
        inner, llm = self.provider(lambda: flag["why"])
        session = llm.start_session(system="s")
        session.send("first")
        flag["why"] = "LEASE_LOST"
        with self.assertRaises(RunCancelled) as cm:
            session.send("second")
        self.assertEqual(cm.exception.code, "LEASE_LOST")
        with self.assertRaises(RunCancelled):
            llm.count_tool_calls(1)
        self.assertEqual(len(inner.requests), 1)            # the second call never reached the provider
        self.assertEqual(llm.guard.run.tool_calls, 0)


class TestOrchestratorCancel(OrchestratorCase):
    def run_cancel(self, agents, script, cancel):
        provider = ScriptedProvider(script, model="m", max_tokens=100)
        o = orch.ReviewOrchestrator(provider=provider, limits=unlimited(), prices=PriceBook({"m": _p(1, 2)}), cancel=cancel)
        return o.run(self.access, 3, agents, trigger="TEST"), provider

    def test_cancel_mid_agent_stops_the_review_and_skips_later_agents(self):
        state = {"calls": 0}

        def cancel():
            return "LEASE_LOST" if state["calls"] >= 1 else None

        class Counting(EchoAgent):
            def run(self, ctx):
                session = ctx.llm.start_session(system="t")
                for i in range(3):
                    session.send(f"step {i}")
                    state["calls"] += 1
                raise AssertionError("not reached")

        result, provider = self.run_cancel([Counting("A"), EchoAgent("B")], [scripted_turn("x")] * 4, cancel)
        self.assertEqual((result.status, result.reason), (RunStatus.INCOMPLETE, "LEASE_LOST"))
        self.assertEqual(result.outcomes["A"].status, RunStatus.INCOMPLETE)
        self.assertEqual(result.skipped_agents, ["B"])
        self.assertEqual(len(provider.requests), 1)

    def test_cancel_before_an_agent_starts_spends_nothing(self):
        result, provider = self.run_cancel([EchoAgent("A")], [scripted_turn("x")], lambda: "LEASE_LOST")
        self.assertEqual((result.status, result.reason), (RunStatus.INCOMPLETE, "LEASE_LOST"))
        self.assertEqual((result.skipped_agents, provider.requests), (["A"], []))

    def test_without_a_cancel_check_the_review_is_unchanged(self):
        result, provider = self.run_cancel([EchoAgent("A")], [scripted_turn("x")], None)
        self.assertEqual(result.status, RunStatus.COMPLETED)
        self.assertEqual(len(provider.requests), 1)


class TestSettingsAndKinds(unittest.TestCase):
    def test_defaults_keep_auto_review_off(self):
        s = jobs.ReviewSettings.from_env({})
        self.assertFalse(s.auto_review)
        self.assertEqual((s.agents, s.job_max_attempts, s.max_attempts_per_head), (("LOGIC",), 2, 3))

    def test_environment_overrides_and_validation(self):
        s = jobs.ReviewSettings.from_env({"AUTO_REVIEW": "on", "REVIEW_AGENTS": "logic, security", "REVIEW_LEASE_SECONDS": "300"})
        self.assertEqual((s.auto_review, s.agents, s.lease_seconds), (True, ("LOGIC", "SECURITY"), 300.0))
        for bad in ({"REVIEW_LEASE_SECONDS": "5"}, {"REVIEW_JOB_MAX_ATTEMPTS": "x"}, {"REVIEW_AGENTS": " , "}):
            with self.assertRaises(ConfigurationError):
                jobs.ReviewSettings.from_env(bad)
        self.assertFalse(jobs.ReviewSettings.from_env({"AUTO_REVIEW": "maybe"}).auto_review)

    def test_worker_kinds(self):
        self.assertEqual(parse_kinds(None), queue.INDEXING_KINDS)
        self.assertNotIn("AGENT_REVIEW", parse_kinds(""))
        self.assertEqual(parse_kinds("agent_review"), ("AGENT_REVIEW",))
        self.assertEqual(parse_kinds("PR_OVERLAY, FULL ,PR_OVERLAY"), ("PR_OVERLAY", "FULL"))
        with self.assertRaises(SystemExit):
            parse_kinds("NOPE")

    def test_lane(self):
        self.assertEqual(jobs.lane(7), "REVIEW:7")
