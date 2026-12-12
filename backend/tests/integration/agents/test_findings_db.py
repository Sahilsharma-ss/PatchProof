"""
L3 on a real pull request layer (local test database): the Logic Agent's findings are re-read at the pins, deduplicated and
stored in agent_findings; the review report and the findings API serve them with the repository's authorization. The model is
scripted (no API calls); its turns read the line numbers from the tool results it was sent.
"""
from __future__ import annotations

from sqlalchemy import delete, select, text

from app.agents.core.contracts import RunStatus
from app.agents.findings import findings_available, record_findings
from app.agents.findings.records import EvidenceCheck, FindingRecord
from app.agents.llm.fake import scripted_turn
from app.agents.logic import LogicAgent
from app.agents.usage.store import ReviewStore
from database.models import AgentFinding, AgentReview
from database.models.repository import Repository
from tests.integration.agents.test_agent_reviews import access
from tests.integration.agents.test_logic_agent_db import FRACTION_PR, orchestrator, scripted_investigation, source_line

CALL, NEW, OLD = "    return apply_discount(price, 10)", "    return price * (1 - pct)", "    return price * (1 - pct / 100)"


def ev(v, p, n, q):
    return {"version": v, "path": p, "start_line": n, "end_line": n, "quote": q}


def mixed_script():
    """Investigate like L2's test, then submit: a valid finding, a duplicate of it, one whose location runs past the end of the
    file (L2 checks quotes, not location ranges, so only L3 catches it) and an invented quote the agent itself refuses. Three
    submissions: the agent asks for corrections twice, then keeps what it could check."""
    seen = {}
    base = scripted_investigation(seen)
    lines = {}

    def submission(req):
        if not lines:
            parts = [r.content for r in req.message]
            ctx = seen["context"]
            lines.update(call=source_line(parts[1], CALL, ctx), new=source_line(parts[2], NEW, ctx),
                         old=source_line(parts[3], OLD, ctx))
        n = lines["call"]
        common = {"category": "contract_mismatch", "confidence": "high", "pr_relation": "exposed", "symbol": "checkout",
                  "path": "checkout.py", "explanation": "apply_discount now takes a fraction; checkout() passes 10.",
                  "trigger": "checkout(100) returns -900."}
        valid = {**common, "title": "checkout() passes a percentage", "severity": "high", "start_line": n, "end_line": n,
                 "evidence": [ev("pr", "checkout.py", n, CALL), ev("pr", "pricing.py", lines["new"], NEW),
                              ev("base", "pricing.py", lines["old"], OLD)]}
        duplicate = {**common, "title": "Discount unit mismatch at the call site", "severity": "critical", "start_line": n - 1,
                     "end_line": n, "evidence": [ev("pr", "checkout.py", n, CALL)]}
        past_end = {**common, "title": "Call site past the end", "category": "boundary", "severity": "low", "start_line": n,
                    "end_line": n + 40, "evidence": [ev("pr", "checkout.py", n, CALL)]}
        invented = {**common, "title": "Rounding error in checkout", "severity": "medium", "start_line": n, "end_line": n,
                    "category": "wrong_value", "evidence": [ev("pr", "checkout.py", n, "    return round(apply_discount(price, 10))")]}
        return scripted_turn(tool_calls=[("submit_review", {"summary": "One caller is wrong.",
                                                            "findings": [valid, duplicate, past_end, invented]})], model="m")

    return base[:2] + [submission, submission, submission]


def run_mixed(prw):
    prw.make_pr(2, files=FRACTION_PR, deleted=[])
    return orchestrator(prw, mixed_script()).run(access(prw), 2, [LogicAgent()], trigger="TEST", user_id=prw.alice)


def test_end_to_end_a_mix_of_valid_and_invalid_findings_is_validated_and_stored(prw):
    result = run_mixed(prw)
    out = result.outcomes["LOGIC"]
    assert (result.status, out.status) == (RunStatus.COMPLETED, RunStatus.COMPLETED), out.error
    v = out.result["validation"]
    assert (v["status"], v["submitted"], v["agent_rejected"], v["suspected"], v["rejected_evidence"], v["merged_away"]) == (
        "CHECKED", 3, 1, 1, 2, 1)
    assert out.summary == "1 suspected logic issue (2 rejected at validation)"
    with prw.sf() as s:
        rows = s.execute(select(AgentFinding).where(AgentFinding.review_id == result.review_id)
                         .order_by(AgentFinding.seq)).scalars().all()
    assert [(r.seq, r.status, r.local_id) for r in rows] == [(1, "SUSPECTED", "L1+L2"), (2, "REJECTED_EVIDENCE", "L3"),
                                                             (3, "REJECTED_EVIDENCE", "R1")]
    good, past, bad = rows
    assert past.rejection_reasons == ["location: lines 5-45 are outside checkout.py (pr), which has 5 lines"]
    assert all(e["valid"] for e in past.evidence)                   # its quote is right; the location is not
    assert (good.severity, good.merged_from, good.path, good.version) == ("critical", ["L1", "L2"], "checkout.py", "pr")
    assert sorted(good.merged_titles) == ["Discount unit mismatch at the call site", "checkout() passes a percentage"]
    assert all(e["valid"] and e["verified_lines"] for e in good.evidence) and len(good.evidence) == 3
    assert good.affected_symbols and good.affected_symbols[0]["qualified_name"].endswith("checkout")
    assert good.head_sha == result.context.pins.head_sha and good.repo_id == prw.repo_id
    assert bad.title == "Rounding error in checkout" and bad.evidence[0]["valid"] is False
    assert bad.rejection_reasons[0].startswith("refused by the agent:")
    cov = out.result["coverage"]
    assert cov["available"] and cov["reviewed"] >= 1 and cov["symbols_total"] >= 1


def test_findings_api_detail_and_dashboard_are_authorized(prw):
    result = run_mixed(prw)
    url = f"/api/repositories/{prw.gid}/findings"
    body = prw.c_alice.get(url).json()
    assert body["available"] and body["total"] == 1 and body["counts"] == {"SUSPECTED": 1, "REJECTED_EVIDENCE": 2, "VERIFIED": 0}
    assert [f["status"] for f in body["findings"]] == ["SUSPECTED"]
    assert prw.c_alice.get(url, params={"status": "ALL"}).json()["total"] == 3
    assert [f["local_id"] for f in prw.c_alice.get(url, params={"status": "REJECTED_EVIDENCE"}).json()["findings"]] == ["L3", "R1"]
    assert prw.c_alice.get(url, params={"severity": "low"}).json()["total"] == 0
    assert prw.c_alice.get(url, params={"pr_number": 2}).json()["total"] == 1
    assert prw.c_alice.get(url, params={"status": "BOGUS"}).status_code == 422
    assert prw.c_alice.get(url, params={"severity": "BOGUS"}).status_code == 422
    assert prw.c_bob.get(url).status_code == 404                     # not bob's repository
    assert prw.c_anon.get(url).status_code == 401

    detail = prw.c_alice.get(f"/api/repositories/{prw.gid}/reviews/{result.review_id}").json()
    assert detail["findings_available"] is True
    run = detail["runs"][0]
    assert [f["status"] for f in run["findings"]] == ["SUSPECTED", "REJECTED_EVIDENCE", "REJECTED_EVIDENCE"]
    assert run["result"]["validation"]["status"] == "CHECKED"
    listing = prw.c_alice.get(f"/api/repositories/{prw.gid}/reviews").json()
    assert (listing["items"][0]["runs"][0]["findings"], listing["items"][0]["runs"][0]["rejected_findings"]) == (1, 2)

    assert prw.c_alice.get("/api/usage/me").json()["findings"] == {"SUSPECTED": 1, "REJECTED_EVIDENCE": 2, "VERIFIED": 0}
    assert prw.c_bob.get("/api/usage/me").json()["findings"] == {"SUSPECTED": 0, "REJECTED_EVIDENCE": 0, "VERIFIED": 0}


def _record(local_id="L1", status="SUSPECTED"):
    return FindingRecord(local_id=local_id, agent="LOGIC", title="t", category="boundary", severity="low", confidence="medium",
                         pr_relation="introduced", symbol=None, path="a.py", start_line=1, end_line=2, explanation="e",
                         trigger=None, status=status, evidence=[EvidenceCheck("pr", "a.py", 1, 1, "x", valid=True,
                                                                               verified_lines=[1, 1])])


def test_store_round_trip_rls_and_cascade_on_repository_delete(prw):
    store = ReviewStore(prw.sf)
    rid = store.create_review(repo_id=prw.repo_id, pr_number=1, trigger="TEST", user_id=prw.alice, agents=["LOGIC"], limits={})
    run = store.create_run(review_id=rid, repo_id=prw.repo_id, agent="LOGIC", seq=1, provider="p", model="m",
                           prompt_version="v", limits={})
    n = record_findings(store, run_id=run, review_id=rid, repo_id=prw.repo_id, pr_number=1, head_sha="a" * 40, agent="LOGIC",
                        records=[_record(), _record("R1", "REJECTED_EVIDENCE")])
    assert n == 2
    assert record_findings(store, run_id=run, review_id=rid, repo_id=prw.repo_id, pr_number=1, head_sha=None, agent="LOGIC",
                           records=[]) == 0
    with prw.sf() as s:
        assert findings_available(s)
        rows = s.execute(select(AgentFinding).where(AgentFinding.run_id == run).order_by(AgentFinding.seq)).scalars().all()
        assert [(r.seq, r.local_id, r.status, r.dedup_key) for r in rows] == [(1, "L1", "SUSPECTED", "a.py|boundary"),
                                                                             (2, "R1", "REJECTED_EVIDENCE", "a.py|boundary")]
        assert rows[0].evidence == [{"version": "pr", "path": "a.py", "start_line": 1, "end_line": 1, "quote": "x",
                                     "valid": True, "problem": None, "verified_lines": [1, 1]}]
        rls = s.execute(text("SELECT relrowsecurity FROM pg_class WHERE relname = 'agent_findings'")).scalar()
        grants = s.execute(text("SELECT count(*) FROM information_schema.role_table_grants WHERE table_name = 'agent_findings' "
                                "AND grantee IN ('anon', 'authenticated', 'PUBLIC')")).scalar()
        assert (rls, grants) == (True, 0)
        bad = s.execute(text("SELECT count(*) FROM pg_constraint WHERE conname = 'agent_findings_status_check'")).scalar()
        assert bad == 1
    # deleting the review removes its findings; deleting the repository removes everything left
    with prw.sf() as s:
        s.execute(delete(AgentReview).where(AgentReview.review_id == rid))
        s.commit()
        assert s.execute(select(AgentFinding).where(AgentFinding.run_id == run)).first() is None
    result = run_mixed(prw)
    with prw.sf() as s:
        assert s.execute(select(AgentFinding).where(AgentFinding.review_id == result.review_id)).first() is not None
        s.execute(delete(Repository).where(Repository.repo_id == prw.repo_id))
        s.commit()
        assert s.execute(select(AgentFinding).where(AgentFinding.repo_id == prw.repo_id)).first() is None


def test_cli_trace_file_writes_the_transcript_outside_git_only(prw, tmp_path, capsys):
    import json
    import os

    import pytest

    from scripts.run_review import main
    prw.make_pr(2, files=FRACTION_PR, deleted=[])
    script = tmp_path / "turns.json"
    script.write_text(json.dumps([{"tool_calls": [["list_changed_symbols", {"offset": 0}]]},
                                  {"tool_calls": [["submit_review", {"summary": "Nothing wrong.", "findings": []}]]}]))
    out = tmp_path / "trace.json"
    args = ["--github-repo-id", str(prw.gid), "--pr", "2", "--agent", "logic", "--script", str(script), "--no-persist"]
    assert main(args + ["--trace-file", str(out)]) == 0
    data = json.loads(out.read_text())
    assert oct(os.stat(out).st_mode & 0o777) == "0o600"
    [session] = data["sessions"]
    assert [t["response"]["tool_calls"][0]["name"] for t in session["turns"]] == ["list_changed_symbols", "submit_review"]
    assert "apply_discount" in session["turns"][1]["request"]["tool_results"][0]["content"]   # the real tool result
    assert data["pr_number"] == 2 and "transcript written to" in capsys.readouterr().out
    with pytest.raises(SystemExit):                                   # never into the git work tree, never over a file
        main(args + ["--trace-file", os.path.join(os.path.dirname(__file__), "trace.json")])
    with pytest.raises(SystemExit):
        main(args + ["--trace-file", str(out)])
    assert not os.path.exists(os.path.join(os.path.dirname(__file__), "trace.json"))
