"""
The Logic Agent end to end on a real pull request layer (indexing engine + overlay builder, local test database), through the
review orchestrator with persistence. The model is scripted, but its later turns read the tool results it was sent (ids, line
numbers), as a real model would: no API calls.

PR 2 changes apply_discount in pricing.py to take a fraction; checkout.py is unchanged and still passes 10 (a percentage).
"""
from __future__ import annotations

import re

from sqlalchemy import select, text

from app.agents.core.contracts import RunStatus
from app.agents.llm.fake import ScriptedProvider, scripted_turn
from app.agents.logic import LogicAgent
from app.agents.orchestration import ReviewOrchestrator
from app.agents.usage.limits import LimitSet
from app.agents.usage.store import ReviewStore
from database.models import AgentReview, AgentRun, AgentToolCall
from tests.integration.agents.test_agent_reviews import PRICES, access, limits
from tests.integration.retrieval.test_pr_retrieval import set_main_generation

FRACTION_PR = {"pricing.py": """
    def apply_discount(price, pct):
        return price * (1 - pct)

    class Cart:
        def total(self, items):
            return sum(items)
"""}


def results_text(req) -> str:
    return "\n".join(r.content for r in req.message) if isinstance(req.message, list) else req.message


def line_of(blob: str, code: str) -> int:
    """The line number the tool printed for `code` ("   5| code")."""
    m = re.search(r"^\s*(\d+)\| " + re.escape(code) + r"$", blob, re.M)
    assert m, f"{code!r} not in a tool result"
    return int(m.group(1))


def context_line(context: str, code: str) -> int:
    """The line number of `code` in a source block of the review context ("... lines S-E...:" then a fenced block)."""
    for m in re.finditer(r"lines (\d+)-\d+[^\n]*:\n```\w*\n(.*?)```", context, re.S):
        body = m.group(2).splitlines()
        if code in body:
            return int(m.group(1)) + body.index(code)
    raise AssertionError(f"{code!r} not in the review context")


def source_line(part: str, code: str, context: str) -> int:
    """From a tool result, or from the review context when the tool said the context already showed it."""
    return context_line(context, code) if part.startswith("ALREADY_SHOWN") else line_of(part, code)


def scripted_investigation(capture):
    def turn1(req):
        capture["context"] = req.message
        return scripted_turn(tool_calls=[("list_changed_symbols", {"offset": 0}),
                                         ("search_symbols", {"query": "checkout", "path_prefix": None})], model="m")

    def turn2(req):
        blob = results_text(req)
        capture["listing"] = blob
        m = re.search(r"apply_discount \(\w+\) pricing\.py:\d+ pr=(\S+)", blob)
        assert m, blob
        pr_id = m.group(1)
        return scripted_turn(tool_calls=[("get_relationships", {"symbol_id": pr_id}),
                                         ("get_file_source", {"path": "checkout.py", "start_line": 1, "end_line": 10, "version": "pr"}),
                                         ("get_file_source", {"path": "pricing.py", "start_line": 1, "end_line": 10, "version": "pr"}),
                                         ("get_file_source", {"path": "pricing.py", "start_line": 1, "end_line": 10, "version": "base"})],
                             model="m")

    def turn3(req):
        blob = results_text(req)
        capture["turn2"] = blob
        new, old = "    return price * (1 - pct)", "    return price * (1 - pct / 100)"
        call = "    return apply_discount(price, 10)"
        # the three file results, in call order: checkout (pr), pricing (pr), pricing (base)
        parts = [r.content for r in req.message]
        assert parts[1].startswith("ALREADY_SHOWN")        # checkout.py is small and unchanged: the context showed it whole
        ln_call = source_line(parts[1], call, capture["context"])
        ln_new, ln_old = source_line(parts[2], new, capture["context"]), source_line(parts[3], old, capture["context"])
        ev = lambda v, p, n, q: {"version": v, "path": p, "start_line": n, "end_line": n, "quote": q}  # noqa: E731
        finding = {"title": "checkout() still passes a percentage to apply_discount", "category": "contract_mismatch",
                   "severity": "high", "confidence": "high", "pr_relation": "exposed", "symbol": "checkout", "path": "checkout.py",
                   "start_line": ln_call, "end_line": ln_call,
                   "explanation": "apply_discount now expects a fraction; unchanged checkout() passes 10, so prices become negative.",
                   "trigger": "checkout(100) returns -900 instead of 90.",
                   "evidence": [ev("pr", "checkout.py", ln_call, call), ev("pr", "pricing.py", ln_new, new),
                                ev("base", "pricing.py", ln_old, old)]}
        return scripted_turn(tool_calls=[("submit_review", {"summary": "apply_discount changed units; one caller is wrong.",
                                                            "findings": [finding]})], model="m")

    return [turn1, turn2, turn3]


def orchestrator(w, script, lim=None):
    return ReviewOrchestrator(provider=ScriptedProvider(script, model="m", max_tokens=500), limits=lim or limits(),
                              store=ReviewStore(w.sf), prices=PRICES, session_factory=w.sf)


def test_logic_agent_finds_a_cross_file_bug_and_everything_is_persisted(prw):
    prw.make_pr(2, files=FRACTION_PR, deleted=[])
    capture = {}
    result = orchestrator(prw, scripted_investigation(capture)).run(access(prw), 2, [LogicAgent()], trigger="TEST",
                                                                    user_id=prw.alice)
    out = result.outcomes["LOGIC"]
    assert (result.status, out.status) == (RunStatus.COMPLETED, RunStatus.COMPLETED), out.error
    [f] = out.result["findings"]
    assert (f["status"], f["path"], f["pr_relation"]) == ("SUSPECTED", "checkout.py", "exposed")
    assert all(e["verified_lines"] for e in f["evidence"])
    assert "checkout.py" in out.result["investigation"]["files_examined"]       # an unchanged file, read through the PR view
    assert "callers (2)" in capture["turn2"]                                     # relationships reach the unchanged callers
    assert "- checkout (checkout.py:4)" in capture["turn2"]

    with prw.sf() as s:
        run = s.execute(select(AgentRun).where(AgentRun.review_id == result.review_id)).scalar_one()
        rows = s.execute(select(AgentToolCall).where(AgentToolCall.run_id == run.run_id).order_by(AgentToolCall.seq)).scalars().all()
        review = s.get(AgentReview, result.review_id)
        open_reservations = s.execute(text("SELECT count(*) FROM agent_budget_reservations WHERE review_id = :r"),
                                      {"r": result.review_id}).scalar()
    assert [(r.turn, r.tool, r.outcome) for r in rows] == [
        (1, "list_changed_symbols", "OK"), (1, "search_symbols", "OK"), (2, "get_relationships", "OK"),
        (2, "get_file_source", "OK"), (2, "get_file_source", "OK"), (2, "get_file_source", "OK")]
    assert all(r.result_chars > 0 for r in rows)
    assert (run.status, run.tool_calls, run.llm_calls, review.tool_calls) == ("COMPLETED", 6, 3, 6)
    assert run.result["findings"][0]["title"].startswith("checkout()")
    assert open_reservations == 0                                                  # every reservation settled


def test_reads_are_pinned_and_scoped_to_the_repository(prw):
    prw.make_pr(2, files=FRACTION_PR, deleted=[])
    probes = [("get_file_source", {"path": "../other/pricing.py", "start_line": 1, "end_line": 3, "version": "pr"}),
              ("get_file_source", {"path": "/etc/passwd", "start_line": 1, "end_line": 3, "version": "base"}),
              ("search_symbols", {"query": "apply_discount", "path_prefix": None})]
    seen = {}

    def grab(req):
        seen["results"] = list(req.message)
        return scripted_turn(tool_calls=[("submit_review", {"summary": "nothing", "findings": []})], model="m")

    result = orchestrator(prw, [scripted_turn(tool_calls=probes, model="m"), grab]).run(access(prw), 2, [LogicAgent()],
                                                                                         trigger="TEST")
    assert result.outcomes["LOGIC"].status == RunStatus.COMPLETED
    a, b, c = seen["results"]
    assert a.is_error and "relative to the repository root" in a.content    # traversal never reaches retrieval
    assert b.is_error and "relative to the repository root" in b.content
    assert "pricing.py" in c.content and "other" not in c.content.replace("pricing", "")


def test_the_pull_request_moving_mid_investigation_keeps_the_partial_result(prw):
    prw.make_pr(2, files=FRACTION_PR, deleted=[])

    def move_then_read(req):
        set_main_generation(prw, 1)                                                 # MAIN advances after the pin
        return scripted_turn(tool_calls=[("get_file_source", {"path": "checkout.py", "start_line": 1, "end_line": 5,
                                                              "version": "pr"})], model="m")

    try:
        result = orchestrator(prw, [scripted_turn(tool_calls=[("list_changed_symbols", {"offset": 0})], model="m"),
                                    move_then_read]).run(access(prw), 2, [LogicAgent()], trigger="TEST")
    finally:
        set_main_generation(prw, -1)
    out = result.outcomes["LOGIC"]
    assert (result.status, out.status, out.reason) == (RunStatus.INCOMPLETE, RunStatus.INCOMPLETE, "STALE_SNAPSHOT")
    assert out.result["investigation"]["outcomes"] == {"OK": 1, "REFUSED": 1}
    with prw.sf() as s:
        run = s.execute(select(AgentRun).where(AgentRun.review_id == result.review_id)).scalar_one()
        codes = s.execute(select(AgentToolCall.error_code).where(AgentToolCall.run_id == run.run_id)
                          .order_by(AgentToolCall.seq)).scalars().all()
    assert (run.status, run.status_reason, run.result["investigation"]["turns"]) == ("INCOMPLETE", "STALE_SNAPSHOT", 2)
    assert codes == [None, "STALE_SNAPSHOT"]


def test_budget_exhaustion_is_persisted_with_the_partial_investigation(prw):
    prw.make_pr(2, files=FRACTION_PR, deleted=[])
    capture = {}
    lim = limits(run=LimitSet(tool_calls=3))
    result = orchestrator(prw, scripted_investigation(capture), lim).run(access(prw), 2, [LogicAgent()], trigger="TEST")
    out = result.outcomes["LOGIC"]
    assert (result.status, out.status, out.reason) == (RunStatus.BUDGET_EXHAUSTED, RunStatus.BUDGET_EXHAUSTED, "RUN_TOOL_CALLS")
    assert out.result["investigation"]["executed"] == 2 and out.result["findings"] == []
    with prw.sf() as s:
        run = s.execute(select(AgentRun).where(AgentRun.review_id == result.review_id)).scalar_one()
        n = s.execute(text("SELECT count(*) FROM agent_tool_calls WHERE run_id = :r AND outcome = 'REFUSED'"),
                      {"r": run.run_id}).scalar()
    assert (run.status, run.tool_calls, n) == ("BUDGET_EXHAUSTED", 2, 4)


def test_review_detail_api_shows_results_trace_and_is_authorized(prw):
    import uuid as _uuid
    prw.make_pr(2, files=FRACTION_PR, deleted=[])
    result = orchestrator(prw, scripted_investigation({})).run(access(prw), 2, [LogicAgent()], trigger="TEST", user_id=prw.alice)
    base = f"/api/repositories/{prw.gid}/reviews"

    listing = prw.c_alice.get(base).json()
    run = listing["items"][0]["runs"][0]
    assert (run["agent"], run["status"], run["findings"], run["tool_calls"], run["llm_calls"]) == ("LOGIC", "COMPLETED", 1, 6, 3)

    r = prw.c_alice.get(f"{base}/{result.review_id}")
    assert r.status_code == 200
    body = r.json()
    run = body["runs"][0]
    assert body["tool_trace_available"] is True and run["wall_ms"] is not None
    assert run["result"]["findings"][0]["status"] == "SUSPECTED"
    assert [t["tool"] for t in run["tool_trace"]][:2] == ["list_changed_symbols", "search_symbols"]

    assert prw.c_bob.get(f"{base}/{result.review_id}").status_code == 404           # bob cannot read this repository
    assert prw.c_anon.get(f"{base}/{result.review_id}").status_code == 401
    assert prw.c_alice.get(f"{base}/{_uuid.uuid4()}").status_code == 404
    assert prw.c_alice.get(f"{base}/not-a-uuid").status_code == 422


def test_dashboard_lists_reviews_that_need_attention(prw):
    prw.make_pr(2, files=FRACTION_PR, deleted=[])
    lim = limits(run=LimitSet(tool_calls=3))
    stopped = orchestrator(prw, scripted_investigation({}), lim).run(access(prw), 2, [LogicAgent()], trigger="TEST", user_id=prw.alice)
    orchestrator(prw, scripted_investigation({})).run(access(prw), 2, [LogicAgent()], trigger="TEST", user_id=prw.alice)
    me = prw.c_alice.get("/api/usage/me").json()
    assert [(a["review_id"], a["status"], a["status_reason"], a["repository_id"], a["pr_number"]) for a in me["needs_attention"]] == [
        (str(stopped.review_id), "BUDGET_EXHAUSTED", "RUN_TOOL_CALLS", prw.gid, 2)]          # the completed one is not listed
    assert prw.c_bob.get("/api/usage/me").json()["needs_attention"] == []
