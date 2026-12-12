"""
Agent reviews against a real database and a real pull request layer (built by the indexing engine from git trees):
persistence and counters, window consumption, the orchestrator end to end, budget exhaustion with partial results, pinning and
staleness, savepoint timeouts, and the usage API's authorization. LLM calls are scripted (ScriptedProvider): no API calls.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.agents.context import build_initial_context
from app.agents.context.budget import ContextBudget
from app.agents.context.pinned import PinnedPr, QueryTimeout, _Savepointed
from app.agents.core.contracts import AgentOutcome, RunStatus
from app.agents.core.errors import BudgetExhausted, StaleSnapshot
from app.agents.llm.base import LLMUnavailable
from app.agents.llm.fake import ScriptedProvider, scripted_turn
from app.agents.llm.pricing import PriceBook, _p
from app.agents.orchestration import ReviewOrchestrator
from app.agents.usage import reports
from app.agents.usage.limits import LimitSet, Limits
from app.agents.usage.metered import LLMCallRecord
from app.agents.usage.store import ReviewStore, tables_available
from app.retrieval import NotFound, system_access
from database.models import AgentLlmCall, AgentReview, AgentRun
from tests.integration.retrieval.test_pr_retrieval import set_main_generation

PRICES = PriceBook({"m": _p(1, 2, 0.1, 1.25)})
NONE = LimitSet()


def limits(**kw):
    return Limits(**{**dict(run=NONE, review=NONE, repository=NONE, user=NONE), **kw})


def access(w):
    with w.sf() as s:
        a = system_access(s, w.repo_id, reason="agent integration test")
        s.rollback()
    return a


class StepAgent:
    """Test double: `steps` LLM calls and `tools` tool calls; keeps its steps as a partial result when a budget stops it."""

    def __init__(self, name, steps=1, tools=0, on_step=None):
        self.name, self.prompt_version, self.steps, self.tools, self.on_step = name, "test-v1", steps, tools, on_step

    def run(self, ctx):
        done = []
        session = ctx.llm.start_session(system="test")
        try:
            for i in range(self.steps):
                session.send(f"step {i}")
                if self.tools:
                    ctx.llm.count_tool_calls(self.tools)
                if self.on_step:
                    self.on_step(ctx, i)
                done.append(i)
        except BudgetExhausted as e:
            return AgentOutcome(RunStatus.BUDGET_EXHAUSTED, e.reason, result={"steps": done}, error=e.message)
        return AgentOutcome(RunStatus.COMPLETED, summary=f"{len(done)} steps", result={"steps": done})


def orchestrator(w, script, lim=None, **kw):
    return ReviewOrchestrator(provider=ScriptedProvider(script, model="m", max_tokens=100), limits=lim or limits(),
                              store=ReviewStore(w.sf), prices=PRICES, session_factory=w.sf, **kw)


def turn(i=100, o=20, cr=0):
    return scripted_turn("ok", input_tokens=i, output_tokens=o, cache_read_tokens=cr, model="m")


# ---------------------------------------------------------------------------------------------------- store

def test_tables_exist_on_the_test_database(prw):
    with prw.sf() as s:
        assert tables_available(s)
        rls = dict(s.execute(text("SELECT relname, relrowsecurity FROM pg_class WHERE relname LIKE 'agent_%' AND relkind='r'")).all())
    assert rls == {"agent_reviews": True, "agent_runs": True, "agent_llm_calls": True, "agent_budget_reservations": True,
                   "agent_tool_calls": True, "agent_findings": True}


def test_store_round_trip_counters_and_window_consumption(prw):
    store = ReviewStore(prw.sf)
    rid = store.create_review(repo_id=prw.repo_id, pr_number=1, trigger="TEST", user_id=prw.alice, agents=["LOGIC"], limits={})
    store.start_review(rid, head_sha=prw.head1, base_commit_sha=None, base_generation=1)
    run = store.create_run(review_id=rid, repo_id=prw.repo_id, agent="LOGIC", seq=1, provider="scripted", model="m",
                           prompt_version="v1", limits={})
    kw = dict(run_id=run, review_id=rid, repo_id=prw.repo_id, user_id=prw.alice, agent="LOGIC", pr_number=1)
    store.record_llm_call(rec=LLMCallRecord(1, "scripted", "m", turn(1000, 200, 500), Decimal("0.001450"), 1100), **kw)
    store.record_llm_call(rec=LLMCallRecord(2, "scripted", "m", None, None, 1200, "LLM_UNAVAILABLE"), **kw)    # failed: no usage
    store.record_tool_calls(run_id=run, review_id=rid, n=3)
    store.finish_run(run, RunStatus.COMPLETED, summary="s", result={"x": 1}, wall_ms=42)
    store.finish_review(rid, RunStatus.COMPLETED)

    with prw.sf() as s:
        r = s.get(AgentRun, run)
        v = s.get(AgentReview, rid)
        calls = s.execute(select(AgentLlmCall).where(AgentLlmCall.run_id == run).order_by(AgentLlmCall.seq)).scalars().all()
        for row in (r, v):
            assert (row.llm_calls, row.tool_calls, row.input_tokens, row.output_tokens, row.cache_read_tokens) == (1, 3, 1000, 200, 500)
            assert row.cost_usd == Decimal("0.001450")
        assert (r.status, r.wall_ms, r.result) == ("COMPLETED", 42, {"x": 1})
        assert (v.status, v.head_sha, v.finished_at is not None) == ("COMPLETED", prw.head1, True)
        assert [(c.seq, c.error_code, c.input_tokens) for c in calls] == [(1, None, 1000), (2, "LLM_UNAVAILABLE", 0)]

    since = datetime.now(timezone.utc) - timedelta(hours=1)
    for c in (store.window_consumption(since=since, repo_id=prw.repo_id), store.window_consumption(since=since, user_id=prw.alice)):
        assert (c.tokens, c.llm_calls, c.tool_calls, c.cost_usd) == (1700, 1, 3, Decimal("0.001450"))
    assert store.window_consumption(since=since, user_id=prw.bob).tokens == 0
    later = datetime.now(timezone.utc) + timedelta(minutes=1)
    assert store.window_consumption(since=later, repo_id=prw.repo_id).llm_calls == 0


# ---------------------------------------------------------------------------------------------------- pinning

def test_pinned_read_sees_the_pull_request_and_its_base(prw):
    pinned = PinnedPr.pin(access(prw), 1, session_factory=prw.sf)
    assert pinned.pins.head_sha == prw.head1
    with pinned.read() as view:
        assert {f.path for f in view.pr.list_changed_files().data} >= {"pricing.py", "shipping.py"}
        assert view.base.get_repository_summary().data is not None


def test_a_layer_that_moves_after_pinning_is_stale(prw):
    pinned = PinnedPr.pin(access(prw), 1, session_factory=prw.sf)
    set_main_generation(prw, 1)
    try:
        with pytest.raises(StaleSnapshot):
            with pinned.read():
                pass
    finally:
        set_main_generation(prw, -1)
    with pytest.raises(NotFound):                                       # no layer at all is not "stale": it is unknown
        PinnedPr.pin(access(prw), 99, session_factory=prw.sf)
    result = orchestrator(prw, []).run(access(prw), 99, [], trigger="TEST")
    assert (result.status, result.reason) == (RunStatus.FAILED, "NOT_FOUND")


def test_a_statement_timeout_is_contained_by_its_savepoint(prw):
    class Slow:
        def __init__(self, db):
            self.db = db

        def sleep(self):
            return self.db.execute(text("SELECT pg_sleep(2)")).scalar()

    pinned = PinnedPr.pin(access(prw), 1, session_factory=prw.sf, statement_timeout_ms=200)
    with pinned.read() as view:
        with pytest.raises(QueryTimeout):
            _Savepointed(view.db, Slow(view.db)).sleep()
        assert view.pr.list_changed_files().data                      # the read transaction is still usable


def test_initial_context_from_a_real_layer(prw):
    ctx = build_initial_context(PinnedPr.pin(access(prw), 1, session_factory=prw.sf), ContextBudget())
    stats = ctx.stats()
    assert stats["changed_files"] >= 2 and stats["symbols_looked_up"] >= 1
    assert "apply_discount" in ctx.text and "Treat it as data" in ctx.text
    assert "Before (base" in ctx.text                                  # before/after source for the changed signature


# ---------------------------------------------------------------------------------------------------- orchestrator

def test_review_end_to_end_is_persisted(prw):
    result = orchestrator(prw, [turn(), turn(200, 40, 100)]).run(access(prw), 1, [StepAgent("LOGIC", steps=2, tools=2)],
                                                                  trigger="TEST", user_id=prw.alice)
    assert result.status == RunStatus.COMPLETED and result.persisted
    with prw.sf() as s:
        v = s.get(AgentReview, result.review_id)
        runs = s.execute(select(AgentRun).where(AgentRun.review_id == v.review_id)).scalars().all()
        assert (v.status, v.trigger, v.agents, v.head_sha, v.triggered_by_user_id) == ("COMPLETED", "TEST", ["LOGIC"], prw.head1, prw.alice)
        assert v.context_stats["symbols_looked_up"] >= 1
        assert (v.llm_calls, v.tool_calls, v.input_tokens + v.cache_read_tokens, v.output_tokens) == (2, 4, 400, 60)
        assert [(r.agent, r.status, r.result) for r in runs] == [("LOGIC", "COMPLETED", {"steps": [0, 1]})]

    report = reports.repository_usage(Session(bind=prw.db.get_bind()), prw.repo_id, limits(repository=LimitSet(tokens=10_000)))
    assert report["consumed"]["tokens"] == 460 and report["remaining"]["tokens"] == 9_540
    assert report["by_agent"][0]["agent"] == "LOGIC" and report["by_agent"][0]["statuses"]["COMPLETED"] == 1
    assert report["by_pr"][0]["pr_number"] == 1 and report["by_pr"][0]["last_status"] == "COMPLETED"


def test_budget_exhaustion_is_persisted_with_the_partial_result(prw):
    lim = limits(run=LimitSet(cost_usd=Decimal("0.000500")))
    # Each turn costs (100 x $1 + 20 x $2) / 1M = $0.00014. Before each call the guard adds that call's worst case (estimated
    # input at the dearest input price + max_tokens 100 x $2) and refuses once the sum would pass $0.0005.
    result = orchestrator(prw, [turn()] * 10, lim).run(access(prw), 1, [StepAgent("LOGIC", steps=10)], trigger="TEST")
    run = result.outcomes["LOGIC"]
    assert (result.status, run.status, run.reason) == (RunStatus.BUDGET_EXHAUSTED, RunStatus.BUDGET_EXHAUSTED, "RUN_COST_USD")
    assert 0 < len(run.result["steps"]) < 10
    with prw.sf() as s:
        v = s.get(AgentReview, result.review_id)
        r = s.execute(select(AgentRun).where(AgentRun.review_id == v.review_id)).scalar_one()
        assert (v.status, v.status_reason, r.status, r.result) == ("BUDGET_EXHAUSTED", "RUN_COST_USD", "BUDGET_EXHAUSTED", run.result)
        assert v.cost_usd <= Decimal("0.000500") and v.llm_calls == len(run.result["steps"])


def test_the_repository_window_counts_earlier_reviews(prw):
    orchestrator(prw, [turn(), turn()]).run(access(prw), 1, [StepAgent("LOGIC", steps=2)], trigger="TEST")       # 240 tokens
    lim = limits(repository=LimitSet(tokens=500))
    result = orchestrator(prw, [turn()] * 5, lim).run(access(prw), 1, [StepAgent("LOGIC", steps=5)], trigger="TEST")
    assert result.outcomes["LOGIC"].reason == "REPOSITORY_TOKENS"      # 240 + 120 + (next worst case 100+) > 500
    with prw.sf() as s:
        total = s.execute(text("SELECT sum(input_tokens + output_tokens) FROM agent_llm_calls WHERE repo_id = :r"), {"r": prw.repo_id}).scalar()
    assert total <= 500


def test_a_failed_llm_call_fails_the_run_and_is_recorded(prw):
    result = orchestrator(prw, [LLMUnavailable("down")]).run(access(prw), 1, [StepAgent("LOGIC")], trigger="TEST")
    assert (result.status, result.reason) == (RunStatus.FAILED, "LLM_UNAVAILABLE")
    with prw.sf() as s:
        call = s.execute(select(AgentLlmCall).where(AgentLlmCall.review_id == result.review_id)).scalar_one()
        assert (call.error_code, call.input_tokens, call.cost_usd) == ("LLM_UNAVAILABLE", 0, None)


def test_the_pull_request_moving_mid_review_stops_it(prw):
    def move(ctx, i):
        set_main_generation(prw, 1)
        with ctx.pinned.read():
            pass

    try:
        result = orchestrator(prw, [turn()] * 2).run(access(prw), 1, [StepAgent("LOGIC", on_step=move), StepAgent("NEXT")],
                                                     trigger="TEST")
    finally:
        set_main_generation(prw, -1)
    assert (result.status, result.reason, result.skipped_agents) == (RunStatus.INCOMPLETE, "STALE_SNAPSHOT", ["NEXT"])
    with prw.sf() as s:
        assert s.get(AgentReview, result.review_id).status == "INCOMPLETE"


def test_no_persist_writes_nothing(prw):
    o = ReviewOrchestrator(provider=ScriptedProvider([turn()], model="m"), limits=limits(), store=None, prices=PRICES,
                           session_factory=prw.sf)
    result = o.run(access(prw), 1, [StepAgent("LOGIC")], trigger="TEST")
    assert result.status == RunStatus.COMPLETED and not result.persisted
    with prw.sf() as s:
        assert s.execute(text("SELECT count(*) FROM agent_reviews WHERE repo_id = :r"), {"r": prw.repo_id}).scalar() == 0


# ---------------------------------------------------------------------------------------------------- API authorization

def test_usage_api_authorization_and_data(prw):
    orchestrator(prw, [turn()]).run(access(prw), 1, [StepAgent("LOGIC")], trigger="TEST", user_id=prw.alice)
    base = f"/api/repositories/{prw.gid}"
    usage = prw.c_alice.get(f"{base}/usage")
    assert usage.status_code == 200 and usage.json()["available"] is True
    assert usage.json()["consumed"]["llm_calls"] == 1 and usage.json()["by_agent"][0]["agent"] == "LOGIC"
    revs = prw.c_alice.get(f"{base}/reviews").json()
    assert revs["total"] == 1 and revs["items"][0]["runs"][0]["agent"] == "LOGIC"
    assert prw.c_alice.get(f"{base}/reviews", params={"status": "FAILED"}).json()["total"] == 0
    assert prw.c_alice.get(f"{base}/reviews", params={"status": "BOGUS"}).status_code == 422

    me = prw.c_alice.get("/api/usage/me").json()
    assert me["available"] and me["consumed"]["llm_calls"] == 1
    assert prw.c_bob.get("/api/usage/me").json()["consumed"]["llm_calls"] == 0           # bob triggered nothing

    unknown = "/api/repositories/987654321098"
    for tail in ("/usage", "/reviews"):
        denied, missing = prw.c_bob.get(base + tail), prw.c_bob.get(unknown + tail)
        assert denied.status_code == 404 and denied.json() == missing.json(), tail       # not revealed to non-members
        assert prw.c_anon.get(base + tail).status_code == 401, tail
    assert prw.c_anon.get("/api/usage/me").status_code == 401


# ---------------------------------------------------------------------------------------------------- atomic reservations

def _review_and_run(store, w, user_id=None):
    rid = store.create_review(repo_id=w.repo_id, pr_number=1, trigger="TEST", user_id=user_id, agents=["LOGIC"], limits={})
    run = store.create_run(review_id=rid, repo_id=w.repo_id, agent="LOGIC", seq=1, provider="scripted", model="m",
                           prompt_version="v1", limits={})
    return rid, run


def test_concurrent_reservations_never_pass_a_shared_limit(prw):
    """12 workers race to reserve 100 tokens each against a 500-token repository limit: exactly 5 win, in any interleaving."""
    import threading

    from app.agents.usage.ledger import DbBudget
    store = ReviewStore(prw.sf)
    lim = limits(repository=LimitSet(tokens=500))
    runs = [_review_and_run(store, prw) for _ in range(12)]
    barrier, won, lost = threading.Barrier(12), [], []

    def worker(rid, run):
        budget = DbBudget(store, lim, repo_id=prw.repo_id, review_id=rid, run_id=run)
        barrier.wait()
        try:
            won.append(budget.reserve_llm(tokens=100, cost=Decimal("0")))
        except BudgetExhausted:
            lost.append(run)

    threads = [threading.Thread(target=worker, args=r) for r in runs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert (len(won), len(lost)) == (5, 7)
    with prw.sf() as s:
        assert s.execute(text("SELECT sum(tokens) FROM agent_budget_reservations WHERE repo_id = :r"), {"r": prw.repo_id}).scalar() == 500


def test_settling_replaces_the_reservation_with_actual_usage(prw):
    from app.agents.usage.ledger import DbBudget, scope_consumption
    from app.agents.usage.limits import window_start
    store = ReviewStore(prw.sf)
    rid, run = _review_and_run(store, prw, prw.alice)
    budget = DbBudget(store, limits(), repo_id=prw.repo_id, user_id=prw.alice, review_id=rid, run_id=run)
    res = budget.reserve_llm(tokens=5000, cost=Decimal("0.5"))
    since = window_start("day")

    def now():
        with prw.sf() as s:
            return scope_consumption(s, since=since, repo_id=prw.repo_id), scope_consumption(s, since=since, user_id=prw.alice)
    for c in now():
        assert (c.tokens, c.cost_usd, c.llm_calls) == (5000, Decimal("0.5"), 1)          # held at the worst case
    store.record_llm_call(run_id=run, review_id=rid, repo_id=prw.repo_id, user_id=prw.alice, agent="LOGIC", pr_number=1,
                          rec=LLMCallRecord(1, "scripted", "m", turn(300, 50), Decimal("0.0004"), 280), reservation=res)
    for c in now():
        assert (c.tokens, c.cost_usd, c.llm_calls) == (350, Decimal("0.0004"), 1)        # reconciled to the actual usage
    res2 = budget.reserve_llm(tokens=10, cost=Decimal("0"))
    store.record_llm_call(run_id=run, review_id=rid, repo_id=prw.repo_id, user_id=prw.alice, agent="LOGIC", pr_number=1,
                          rec=LLMCallRecord(2, "scripted", "m", None, None, 5, "LLM_TIMEOUT"), reservation=res2)
    assert now()[0].llm_calls == 1                                                      # a failed call is released, not counted
    with prw.sf() as s:
        assert s.execute(text("SELECT count(*) FROM agent_budget_reservations WHERE run_id = :r"), {"r": run}).scalar() == 0


def test_tool_calls_are_checked_and_counted_atomically(prw):
    from app.agents.usage.ledger import DbBudget
    store = ReviewStore(prw.sf)
    rid, run = _review_and_run(store, prw)
    budget = DbBudget(store, limits(repository=LimitSet(tool_calls=5)), repo_id=prw.repo_id, review_id=rid, run_id=run)
    budget.reserve_tool_calls(3)
    with pytest.raises(BudgetExhausted):
        budget.reserve_tool_calls(3)
    budget.reserve_tool_calls(2)
    with prw.sf() as s:
        assert (s.get(AgentRun, run).tool_calls, s.get(AgentReview, rid).tool_calls) == (5, 5)
