"""
L3 without a database: validation of findings at the pins (re-read through a retrieval double), deduplication, coverage, the
orchestrator hook, the transcript recorder and the report helpers. No network, no API calls.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace as NS

from app.agents.context.budget import ContextBudget
from app.agents.context.builder import InitialContext
from app.agents.context.render import render_context
from app.agents.core.contracts import RunStatus
from app.agents.core.errors import StaleSnapshot
from app.agents.findings import (REJECTED_EVIDENCE, SUSPECTED, compute_coverage, dedupe, process_findings,
                                 validate_findings)
from app.agents.findings.records import EvidenceCheck, FindingRecord
from app.agents.llm.fake import ScriptedProvider, scripted_turn
from app.agents.llm.recording import RecordingProvider, refuse_inside, write_transcript
from app.agents.logic import LogicAgent
from app.agents.logic.evidence import SeenSources
from app.agents.logic.tools import ToolBox
from app.agents.orchestration import ReviewOrchestrator
from app.agents.usage.reports import _result_brief
from app.retrieval.errors import InvalidArgument, NotFound, SourceUnavailable
from app.retrieval.review_context import ReviewContext, ReviewSymbol
from tests.unit.agents.test_logic_agent import (CHECKOUT, FILES, PINS, SUMMARY, StubPinned, StubRetrieval, finding,
                                                initial_context, investigate, submit, unlimited)

SYMBOLS = {("pr", "checkout.py"): [NS(symbol_id="pr-total", name="total", qualified_name="total")],
           ("pr", "pricing.py"): [NS(symbol_id="pr-apply", name="apply_discount", qualified_name="apply_discount")],
           ("base", "pricing.py"): [NS(symbol_id="base-apply", name="apply_discount", qualified_name="apply_discount")]}


class Svc(StubRetrieval):
    """The L2 retrieval double, with get_file_source / list_file_symbols as the real ones (signatures, errors)."""

    def __init__(self, version, files=None, fail=None):
        super().__init__(version, fail)
        self.files, self.calls = files or FILES[version], []

    def get_file_source(self, path, *, start_line=None, end_line=None):
        self.calls.append(path)
        if path in self.fail:
            raise self.fail[path]
        if path not in self.files:
            raise NotFound("Not found.")
        lines = self.files[path].splitlines(keepends=True)
        start = start_line or 1
        if start > max(len(lines), 1):
            raise InvalidArgument(f"start_line {start} is beyond the end of the file ({len(lines)} lines).")
        end = min(end_line or len(lines), len(lines))
        return NS(data=NS(path=path, start_line=start, end_line=end, total_lines=len(lines), truncated=False,
                          text="".join(lines[start - 1:end])))

    def list_file_symbols(self, path):
        if path not in self.files:
            raise NotFound("Not found.")
        return NS(data=NS(symbols=SYMBOLS.get((self.v, path), [])))


class Pinned:
    def __init__(self, stale=False, files=None, fail=None):
        self.pins, self.stale, self.reads = PINS, stale, 0
        self.views = NS(pr=Svc("pr", (files or {}).get("pr"), fail), base=Svc("base", (files or {}).get("base"), fail))

    @contextmanager
    def read(self):
        self.reads += 1
        if self.stale:
            raise StaleSnapshot("moved")
        yield NS(pr=self.views.pr, base=self.views.base, db=None)


def ev(version, path, line, quote, end=None):
    return {"version": version, "path": path, "start_line": line, "end_line": end or line, "quote": quote}


CALL = "    return sum(apply_discount(item.price, 10) for item in cart)"
NEW = "    return price * (1 - pct)"
OLD = "    return price * (1 - pct / 100)"


def one(**over):
    [r] = validate_findings(Pinned(), agent="LOGIC", findings=[finding(**over)])
    return r


class TestValidation(unittest.TestCase):
    def test_valid_finding_is_suspected_with_confirmed_lines_and_symbols(self):
        r = one()
        self.assertEqual(r.status, SUSPECTED)
        self.assertEqual([e.valid for e in r.evidence], [True, True, True])
        self.assertEqual([e.verified_lines for e in r.evidence], [[3, 3], [2, 2], [5, 5]])
        self.assertEqual(r.affected_symbols, [{"symbol_id": "pr-total", "qualified_name": "total", "version": "pr"}])
        self.assertEqual(r.rejection_reasons, [])

    def test_quote_off_by_more_than_the_tolerance_is_wrong_lines(self):
        long = {"pr": {**FILES["pr"], "checkout.py": "\n" * 20 + CHECKOUT}, "base": FILES["base"]}
        [r] = validate_findings(Pinned(files=long), agent="LOGIC", findings=[finding(
            start_line=25, end_line=25, evidence=[ev("pr", "checkout.py", 5, CALL)])])     # really at line 25
        self.assertEqual(r.status, REJECTED_EVIDENCE)
        self.assertIn("not in checkout.py (pr) at lines 5-5", r.evidence[0].problem)
        [r] = validate_findings(Pinned(files=long), agent="LOGIC", findings=[finding(
            start_line=25, end_line=25, evidence=[ev("pr", "checkout.py", 23, CALL)])])    # within ±3: accepted
        self.assertEqual((r.status, r.evidence[0].verified_lines), (SUSPECTED, [25, 25]))

    def test_wrong_quote_is_rejected(self):
        r = one(evidence=[ev("pr", "checkout.py", 5, "    return sum(apply_discount(item.price, 0.1) for item in cart)")])
        self.assertEqual(r.status, REJECTED_EVIDENCE)
        self.assertFalse(r.evidence[0].valid)
        self.assertIn("no evidence from the pull request version", r.rejection_reasons[-1])

    def test_nonexistent_path_and_lines_outside_the_file(self):
        r = one(path="ghost.py", evidence=[ev("pr", "ghost.py", 1, "x = 1"), ev("pr", "checkout.py", 50, CALL)])
        self.assertEqual(r.status, REJECTED_EVIDENCE)
        self.assertEqual(r.location_problem, "ghost.py does not exist in the pr version")
        self.assertEqual(r.evidence[0].problem, "ghost.py does not exist in the pr version")
        self.assertIn("outside checkout.py (pr), which has 5 lines", r.evidence[1].problem)
        r = one(start_line=9, end_line=9)                                       # location outside the file
        self.assertEqual(r.status, REJECTED_EVIDENCE)
        self.assertIn("location: lines 9-9 are outside checkout.py", r.rejection_reasons[0])

    def test_base_versus_pr_version(self):
        r = one(evidence=[ev("pr", "pricing.py", 2, OLD)])                     # base code cited as the PR version
        self.assertEqual(r.status, REJECTED_EVIDENCE)
        r = one(evidence=[ev("base", "pricing.py", 2, OLD)])                   # correct, but nothing from the PR
        self.assertEqual(r.status, REJECTED_EVIDENCE)
        self.assertTrue(r.evidence[0].valid)
        r = one(evidence=[ev("base", "pricing.py", 2, OLD), ev("pr", "pricing.py", 3, NEW)])
        self.assertEqual(r.status, SUSPECTED)
        # a file only in base (removed in the PR): the location is checked in base
        removed = {"pr": {k: v for k, v in FILES["pr"].items() if k != "pricing.py"}, "base": FILES["base"]}
        [r] = validate_findings(Pinned(files=removed), agent="LOGIC", findings=[finding(
            path="pricing.py", start_line=2, end_line=2, symbol="apply_discount",
            evidence=[ev("base", "pricing.py", 2, OLD), ev("pr", "checkout.py", 5, CALL)])])
        self.assertEqual((r.status, r.version), (SUSPECTED, "base"))
        self.assertEqual(r.affected_symbols[0]["symbol_id"], "base-apply")

    def test_some_invalid_items_do_not_reject_a_finding_with_valid_pr_evidence(self):
        r = one(evidence=[ev("pr", "checkout.py", 5, CALL), ev("pr", "pricing.py", 3, "invented()")])
        self.assertEqual(r.status, SUSPECTED)
        self.assertEqual([e.valid for e in r.evidence], [True, False])

    def test_unreadable_source_rejects_with_the_reason(self):
        fail = {"checkout.py": SourceUnavailable("OBJECT_MISSING", "gone")}
        [r] = validate_findings(Pinned(fail=fail), agent="LOGIC", findings=[finding(evidence=[ev("pr", "checkout.py", 5, CALL)])])
        self.assertEqual(r.status, REJECTED_EVIDENCE)
        self.assertIn("could not be read (OBJECT_MISSING)", r.evidence[0].problem)

    def test_agent_rejected_findings_are_kept_with_their_reasons(self):
        rej = {"title": "Invented", "reasons": ["evidence 1: the quote was not found"], "raw": finding(title="Invented")}
        out = validate_findings(Pinned(), agent="LOGIC", findings=[finding()], rejected=[rej])
        self.assertEqual([(r.local_id, r.status) for r in out], [("L1", SUSPECTED), ("R1", REJECTED_EVIDENCE)])
        self.assertEqual(out[1].rejection_reasons[0], "refused by the agent: evidence 1: the quote was not found")

    def test_one_read_transaction_and_one_read_per_file(self):
        p = Pinned()
        validate_findings(p, agent="LOGIC", findings=[finding(), finding(title="again")])
        self.assertEqual(p.reads, 1)
        self.assertEqual(sorted(set(p.views.pr.calls)), ["checkout.py", "pricing.py"])
        self.assertEqual(len(p.views.pr.calls), 2)

    def test_stale_layer_means_not_validated(self):
        with self.assertRaises(StaleSnapshot):
            validate_findings(Pinned(stale=True), agent="LOGIC", findings=[finding()])
        rep = process_findings(Pinned(stale=True), None, "LOGIC", {"findings": [finding()], "rejected_findings": []})
        self.assertEqual((rep.validation["status"], rep.validation["reason"], rep.suspected), ("NOT_RUN", "STALE_SNAPSHOT", 0))
        self.assertIn("could not be validated at the pins (STALE_SNAPSHOT)", rep.records[0].rejection_reasons[0])

    def test_malformed_items_never_crash(self):
        out = validate_findings(Pinned(), agent="LOGIC", findings=[{"title": 3, "evidence": [None, {"version": "x"}]}, "junk"])
        self.assertEqual([r.status for r in out], [REJECTED_EVIDENCE])
        self.assertEqual(out[0].evidence[0].problem, "version must be 'pr' or 'base'")


def rec(local_id, start, end, *, category="contract_mismatch", severity="medium", confidence="medium", path="checkout.py",
        title=None, status=SUSPECTED, quote="q"):
    return FindingRecord(local_id=local_id, agent="LOGIC", title=title or f"t{local_id}", category=category, severity=severity,
                         confidence=confidence, pr_relation="exposed", symbol="total", path=path, start_line=start,
                         end_line=end, explanation="", trigger=None, status=status,
                         evidence=[EvidenceCheck("pr", path, start, end, quote + local_id, valid=True)])


class TestDedupe(unittest.TestCase):
    def test_overlapping_same_path_and_category_merge(self):
        a = rec("L1", 10, 12, severity="medium", confidence="high", title="first")
        b = rec("L2", 14, 15, severity="critical", confidence="medium", title="second")      # 14 <= 12 + 2: overlaps
        a.affected_symbols = [{"symbol_id": "s1", "qualified_name": "x", "version": "pr"}]
        b.affected_symbols = [{"symbol_id": "s1", "qualified_name": "x", "version": "pr"}]
        [m] = dedupe([a, b])
        self.assertEqual((m.severity, m.confidence, m.start_line, m.end_line), ("critical", "high", 10, 15))
        self.assertEqual(m.title, "second")                                                  # the strongest member's title
        self.assertEqual(m.merged_titles, ["second", "first"])
        self.assertEqual((m.merged_from, m.local_id), (["L1", "L2"], "L1+L2"))
        self.assertEqual(len(m.evidence), 2)
        self.assertEqual(len(m.affected_symbols), 1)

    def test_chains_merge_transitively_and_order_is_kept(self):
        out = dedupe([rec("L1", 30, 30, path="z.py"), rec("L2", 1, 2), rec("L3", 4, 5), rec("L4", 7, 8)])
        self.assertEqual([(f.path, f.merged_from) for f in out], [("z.py", []), ("checkout.py", ["L2", "L3", "L4"])])

    def test_no_merge_across_category_path_distance_or_status(self):
        out = dedupe([rec("L1", 10, 12), rec("L2", 15, 16), rec("L3", 10, 12, category="boundary"),
                      rec("L4", 10, 12, path="other.py"), rec("R1", 10, 12, status=REJECTED_EVIDENCE)])
        self.assertEqual([f.local_id for f in out], ["L1", "L2", "L3", "L4", "R1"])
        self.assertTrue(all(not f.merged_from for f in out))

    def test_identical_evidence_is_kept_once(self):
        a, b = rec("L1", 5, 5), rec("L2", 5, 5)
        b.evidence = list(a.evidence)
        [m] = dedupe([a, b])
        self.assertEqual(len(m.evidence), 1)


def context_with(symbols, total=None, shown=None):
    b = ReviewContext(pr_number=3, changed_files=[], changed_files_total=0, changed_test_files=[], symbols=symbols,
                      symbols_total=total if total is not None else len(symbols), omitted_symbols=0, impact_nodes=[],
                      impact_available=False, truncated=False, omitted_for_time=1 if total else 0)
    ctx = InitialContext(pins=PINS, repository="acme/shop", summary=SUMMARY, bundle=b, budget=ContextBudget(max_tokens=20_000),
                         build_ms=1)
    ctx.source_shown = shown
    return ctx


def sym(name, change="BODY_CHANGED", start=1, end=3, err=None, path="pricing.py"):
    return ReviewSymbol(symbol_id=f"pr-{name}", base_symbol_id=f"base-{name}", qualified_name=name, path=path, change=change,
                        source=None if err else "x", source_start_line=start, source_end_line=end, source_error=err,
                        base_source="y", base_source_start_line=start, base_source_end_line=end)


class TestCoverage(unittest.TestCase):
    def test_reviewed_how_and_why_not(self):
        ctx = context_with([sym("a"), sym("b", start=10, end=12), sym("c", start=20, end=22), sym("d", err="OBJECT_MISSING"),
                            sym("gone", change="REMOVED", start=40, end=41)], total=7, shown=[0])
        cov = compute_coverage(ctx, {"pr": {"pricing.py": [[11, 11]]}, "base": {"pricing.py": [[41, 50]]}})
        self.assertEqual([(s["qualified_name"], s["how"]) for s in cov["symbols_reviewed"]],
                         [("a", "initial_context"), ("b", "fetched_with_tools"), ("gone", "fetched_with_tools")])
        self.assertEqual(cov["symbols_reviewed"][2]["symbol_id"], "base-gone")
        self.assertEqual([(s["qualified_name"], s["reason"]) for s in cov["symbols_not_reviewed"]],
                         [("c", "left out of the initial context by the token budget and not fetched"),
                          ("d", "source unavailable (OBJECT_MISSING)")])
        self.assertEqual((cov["symbols_total"], cov["reviewed"], cov["not_reviewed"], cov["not_looked_up"]), (7, 3, 4, 2))
        self.assertIn("time budget", cov["not_looked_up_reason"])
        self.assertEqual(compute_coverage(None, {}), {"available": False})

    def test_seen_spans_merge_adjacent_blocks(self):
        s = SeenSources()
        s.add("pr", "a.py", 1, "x\ny\n")
        s.add("pr", "a.py", 3, "z\n")
        s.add("pr", "a.py", 10, "w\n")
        s.add("base", "a.py", 5, "v\n")
        self.assertEqual(s.spans(), {"base": {"a.py": [[5, 5]]}, "pr": {"a.py": [[1, 3], [10, 10]]}})


class TestSourceShown(unittest.TestCase):
    def test_source_left_out_by_the_budget_is_not_seen(self):
        ctx = initial_context()
        self.assertEqual(ctx.source_shown, [0])
        box = ToolBox(pinned=StubPinned(), count_tool_calls=lambda n: None)
        box.seed_from_context(ctx)
        self.assertIsNotNone(box.seen.locate("pr", "pricing.py", "    return price * (1 - pct)"))
        ctx.source_shown = []                                       # rendered without source (compacted)
        box = ToolBox(pinned=StubPinned(), count_tool_calls=lambda n: None)
        box.seed_from_context(ctx)
        self.assertIsNone(box.seen.locate("pr", "pricing.py", "    return price * (1 - pct)"))
        ctx.text = ""
        ctx.source_shown = None                                     # a context nobody rendered: old behaviour kept
        box = ToolBox(pinned=StubPinned(), count_tool_calls=lambda n: None)
        box.seed_from_context(ctx)
        self.assertIsNotNone(box.seen.locate("pr", "pricing.py", "    return price * (1 - pct)"))

    def test_render_records_which_symbols_kept_their_source(self):
        ctx = context_with([sym("a"), sym("b")])
        ctx.budget = ContextBudget(max_tokens=20_000)
        render_context(ctx)
        self.assertEqual(ctx.source_shown, [0, 1])


class FakeStore:
    def __init__(self):
        self.rows, self.finished = [], {}

    def create_review(self, **kw):
        return "rev"

    def __getattr__(self, name):
        return lambda *a, **k: None


class TestOrchestratorHook(unittest.TestCase):
    def run_review(self, script, pinned=None):
        from unittest import mock
        orch = ReviewOrchestrator(provider=ScriptedProvider(script, model="m", max_tokens=500), limits=unlimited())
        ctx = initial_context()
        with mock.patch("app.agents.orchestration.review.PinnedPr.pin", return_value=pinned or Pinned()), \
                mock.patch("app.agents.orchestration.review.build_initial_context", return_value=ctx):
            return orch.run(NS(repo_id="r", assert_issued=lambda: None, full_name="acme/shop"), 3, [LogicAgent()],
                            trigger="TEST")

    def test_findings_are_validated_merged_and_covered_after_the_run(self):
        script = investigate() + [scripted_turn(tool_calls=[submit([finding(), finding(title="Same bug, other words",
                                                                                    severity="critical")])])]
        result = self.run_review(script)
        out = result.outcomes["LOGIC"]
        self.assertEqual(out.status, RunStatus.COMPLETED, out.error)
        v = out.result["validation"]
        self.assertEqual((v["status"], v["submitted"], v["suspected"], v["merged_away"]), ("CHECKED", 2, 1, 1))
        [f] = out.result["validated_findings"]
        self.assertEqual((f["status"], f["severity"], f["merged_from"]), ("SUSPECTED", "critical", ["L1", "L2"]))
        self.assertEqual(out.summary, "1 suspected logic issue")
        cov = out.result["coverage"]
        self.assertEqual((cov["reviewed"], cov["symbols_reviewed"][0]["how"]), (1, "initial_context"))
        self.assertEqual(out.result["seen"]["pr"]["checkout.py"], [[1, 5]])
        self.assertEqual(len(out.result["findings"]), 2)                   # the agent's own list is kept as it was

    def test_a_failing_validation_never_changes_how_the_run_ended(self):
        from unittest import mock
        script = investigate() + [scripted_turn(tool_calls=[submit([finding()])])]
        with mock.patch("app.agents.orchestration.review.process_findings", side_effect=RuntimeError("boom")):
            result = self.run_review(script)
        out = result.outcomes["LOGIC"]
        self.assertEqual(out.status, RunStatus.COMPLETED)
        self.assertEqual(out.result["validation"]["status"], "FAILED")
        self.assertEqual(out.summary, "1 suspected logic issue")

    def test_runs_without_findings_are_untouched(self):
        class Quiet:
            name, prompt_version = "QUIET", "q1"

            def run(self, ctx):
                from app.agents.core.contracts import AgentOutcome
                return AgentOutcome(RunStatus.COMPLETED, result={"note": "nothing"})
        from unittest import mock
        orch = ReviewOrchestrator(provider=ScriptedProvider([], model="m"), limits=unlimited())
        with mock.patch("app.agents.orchestration.review.PinnedPr.pin", return_value=Pinned()), \
                mock.patch("app.agents.orchestration.review.build_initial_context", return_value=initial_context()):
            r = orch.run(NS(repo_id="r", assert_issued=lambda: None), 3, [Quiet()], trigger="TEST")
        self.assertEqual(r.outcomes["QUIET"].result, {"note": "nothing"})


class TestRecordingAndReports(unittest.TestCase):
    def test_recording_provider_passes_through_and_keeps_the_transcript(self):
        inner = ScriptedProvider([scripted_turn("hi", tool_calls=[("x", {"a": 1})])], model="m")
        rp = RecordingProvider(inner)
        s = rp.start_session(system="sys", tools=[])
        turn = s.send("hello", note="n")
        self.assertEqual(turn.tool_calls[0].name, "x")
        self.assertEqual(rp.requests[0].message, "hello")                  # the inner provider saw the same call
        t = rp.to_json()["sessions"][0]
        self.assertEqual((t["system"], t["turns"][0]["request"]["text"], t["turns"][0]["response"]["text"]),
                         ("sys", "hello", "hi"))

    def test_transcripts_are_refused_inside_git_and_written_owner_only(self):
        repo = Path(__file__).resolve().parents[3]
        self.assertIsNotNone(refuse_inside(repo / "trace.json", [repo]))
        self.assertIsNotNone(refuse_inside(Path(__file__).parent / "t.json", []))      # found by walking up to .git
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "t.json"
            self.assertIsNone(refuse_inside(p, [repo]))
            write_transcript(p, {"a": 1})
            self.assertEqual(oct(os.stat(p).st_mode & 0o777), "0o600")
            self.assertEqual(json.loads(p.read_text()), {"a": 1})
            with self.assertRaises(FileExistsError):
                write_transcript(p, {"a": 2})

    def test_result_brief_counts_validated_findings(self):
        self.assertEqual(_result_brief({"findings": [1, 2], "validation": {"status": "CHECKED", "suspected": 1,
                                                                           "rejected_evidence": 1}}),
                         {"findings": 1, "rejected_findings": 1, "stopped_early": None})
        self.assertEqual(_result_brief({"findings": [1, 2]}), {"findings": 2, "stopped_early": None})


if __name__ == "__main__":
    unittest.main()
