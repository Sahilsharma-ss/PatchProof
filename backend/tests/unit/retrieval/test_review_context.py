"""build_review_context: composition, budgets and honesty rules, against a fake PullRequestRetrieval (no database)."""
import unittest
from types import SimpleNamespace as NS

from app.retrieval.errors import InvalidArgument, NotFound, SourceUnavailable
from app.retrieval.pr_schemas import (ChangedFile, ChangedSymbol, EffectiveCall, EffectiveRelationships, ImpactNodeOut, ImpactSummary,
                                      PrImpact, PrSnapshotRef)
from app.retrieval.review_context import CAP_MAX_SYMBOLS, build_review_context
from app.retrieval.schemas import PageInfo, ParseQuality, SymbolRef


def ref(name, path="a.py", sid=None):
    return SymbolRef(symbol_id=sid or name, qualified_name=name, type="function", file_path=path, start_line=1)


def cfile(path, change="MODIFIED", is_test=False):
    return ChangedFile(path=path, change=change, is_test=is_test, parse=ParseQuality(status="PARSED", complete=True))


def csym(name, change="CONTRACT_CHANGED", path="a.py", sid="x"):
    return ChangedSymbol(path=path, change=change, qualified_name=name, symbol_type="function", symbol_id=sid)


def call(caller, resolution="EXACT", target=None):
    return EffectiveCall(call_id="c-" + caller, caller=ref(caller), target=target, callee_expr=caller + "()", resolution=resolution)


class FakePr:
    def __init__(self, files=(), symbols=(), rels=None, impact=None, source_error=None, more=False):
        self.scope = NS(pr_number=7)
        self.files, self.symbols, self.rels, self.impact = list(files), list(symbols), rels or {}, impact
        self.source_error, self.more = source_error, more
        self.source_calls = []

    def snapshot_ref(self):
        return PrSnapshotRef(status="CURRENT", pr_number=7, head_sha="a" * 40, base_generation=3)

    def _page(self, rows, limit):
        return PageInfo(limit=limit, offset=0, returned=len(rows), has_more=self.more)

    def list_changed_files(self, limit=None):
        return NS(data=self.files, page=self._page(self.files, limit))

    def list_changed_symbols(self, limit=None):
        return NS(data=self.symbols, page=self._page(self.symbols, limit))

    def get_effective_relationships(self, symbol_id):
        return NS(data=self.rels[symbol_id])

    def get_symbol_source(self, symbol_id, context_lines=None):
        self.source_calls.append(symbol_id)
        if self.source_error:
            raise self.source_error
        return NS(data=NS(text="def f(): pass\n", start_line=1, end_line=1, truncated=False))

    def get_impact(self, limit=None):
        return NS(data=self.impact)


def rel(symbol, callers=(), calls_out=(), truncated=False):
    return EffectiveRelationships(symbol=symbol, calls_out=list(calls_out), callers=list(callers), edges_out=[], edges_in=[],
                                  truncated=truncated)


def impact(nodes, total=None, truncated=False, status="COMPLETED"):
    n = ImpactSummary(run_id="r", status=status, truncated=truncated, seed_count=1, node_count=total if total is not None else len(nodes),
                      analysis_version=1)
    return PrImpact(run=n, nodes=nodes)


def inode(name):
    return ImpactNodeOut(node_ref=name, channel="CONTRACT", node_kind="SYMBOL", state="IMPACTED", is_seed=False, distance=1)


class TestReviewContext(unittest.TestCase):
    def test_bundles_symbol_with_callers_source_and_impact(self):
        pr = FakePr(files=[cfile("a.py"), cfile("tests/test_a.py", is_test=True), cfile("old_test.py", "DELETED", is_test=True)],
                    symbols=[csym("f", sid="s1")],
                    rels={"s1": rel(ref("f", sid="s1"), callers=[call("checkout"), call("invoice", "INFERRED")],
                                    calls_out=[call("g", target=ref("g"))])},
                    impact=impact([inode("n1")]))
        env = build_review_context(pr)
        d = env.data
        self.assertEqual(env.snapshot.pr_number, 7)
        self.assertEqual(d.pr_number, 7)
        self.assertEqual(d.changed_test_files, ["tests/test_a.py"])          # deleted test files are not listed
        s = d.symbols[0]
        self.assertEqual([c.resolution for c in s.callers], ["EXACT", "INFERRED"])
        self.assertEqual(len(s.callees), 1)
        self.assertEqual(s.source, "def f(): pass\n")
        self.assertTrue(d.impact_available)
        self.assertEqual(len(d.impact_nodes), 1)
        self.assertFalse(d.truncated)

    def test_caller_budget_is_reported_not_silent(self):
        pr = FakePr(symbols=[csym("f", sid="s1")],
                    rels={"s1": rel(ref("f"), callers=[call(f"c{i}") for i in range(5)])}, impact=None)
        s = build_review_context(pr, max_callers=2).data.symbols[0]
        self.assertEqual(len(s.callers), 2)
        self.assertEqual(s.omitted_callers, 3)
        self.assertTrue(build_review_context(pr, max_callers=2).data.truncated)

    def test_symbol_budget_prefers_lookup_able_changes(self):
        syms = [csym("gone", "REMOVED", sid=None), csym("fileLevel", "FILE_CHANGED", sid=None), csym("f", sid="s1")]
        pr = FakePr(symbols=syms, rels={"s1": rel(ref("f"))}, impact=None)
        d = build_review_context(pr, max_symbols=1).data
        self.assertEqual([s.symbol_id for s in d.symbols], ["s1"])           # the one that can be looked up wins the budget
        self.assertEqual(d.omitted_symbols, 2)
        self.assertTrue(d.truncated)

    def test_removed_symbol_gets_no_lookup(self):
        pr = FakePr(symbols=[csym("gone", "REMOVED", sid=None)], impact=None)
        s = build_review_context(pr).data.symbols[0]
        self.assertEqual((s.callers, s.callees, s.source), ([], [], None))
        self.assertEqual(pr.source_calls, [])

    def test_source_failure_is_reported_on_the_symbol_only(self):
        pr = FakePr(symbols=[csym("f", sid="s1"), csym("g", sid="s2", path="b.py")],
                    rels={"s1": rel(ref("f")), "s2": rel(ref("g"))},
                    source_error=SourceUnavailable("no clone"), impact=None)
        d = build_review_context(pr).data
        self.assertEqual([s.source_error for s in d.symbols], ["SOURCE_UNAVAILABLE"] * 2)
        self.assertEqual(len(d.symbols), 2)                                  # the bundle still comes back

    def test_include_source_false_skips_source_reads(self):
        pr = FakePr(symbols=[csym("f", sid="s1")], rels={"s1": rel(ref("f"))}, impact=None)
        build_review_context(pr, include_source=False)
        self.assertEqual(pr.source_calls, [])

    def test_no_impact_run(self):
        d = build_review_context(FakePr(impact=None)).data
        self.assertFalse(d.impact_available)
        self.assertEqual(d.impact_nodes, [])

    def test_impact_truncation_is_reported(self):
        d = build_review_context(FakePr(impact=impact([inode("a")], total=9))).data
        self.assertTrue(d.truncated)
        self.assertEqual(d.impact_total, 9)

    def test_more_pages_than_read_is_truncated(self):
        self.assertTrue(build_review_context(FakePr(files=[cfile("a.py")], impact=None, more=True)).data.truncated)

    def test_budgets_are_clamped_to_caps(self):
        syms = [csym(f"f{i}", sid=f"s{i}") for i in range(CAP_MAX_SYMBOLS + 5)]
        pr = FakePr(symbols=syms, rels={f"s{i}": rel(ref(f"f{i}")) for i in range(CAP_MAX_SYMBOLS + 5)}, impact=None)
        d = build_review_context(pr, max_symbols=10_000).data
        self.assertEqual(len(d.symbols), CAP_MAX_SYMBOLS)

    def test_bad_budgets_raise_invalid_argument(self):
        for bad in ("abc", "5", 2.5, True, -1):
            with self.subTest(bad=bad):
                with self.assertRaises(InvalidArgument):
                    build_review_context(FakePr(impact=None), max_symbols=bad)

    def test_running_or_failed_impact_is_not_reported_as_available(self):
        for status in ("RUNNING", "FAILED"):
            with self.subTest(status=status):
                d = build_review_context(FakePr(impact=impact([inode("partial")], status=status))).data
                self.assertFalse(d.impact_available)
                self.assertEqual(d.impact_status, status)
                self.assertEqual(d.impact_nodes, [])                         # partial nodes are not presented as the answer
                self.assertIsNone(d.impact_total)

    def test_completed_impact_reports_its_status(self):
        d = build_review_context(FakePr(impact=impact([inode("a")]))).data
        self.assertTrue(d.impact_available)
        self.assertEqual(d.impact_status, "COMPLETED")

    def test_unresolved_callees_are_counted_not_silently_dropped(self):
        out = [call("g", target=ref("g")), call("dyn1"), call("dyn2")]   # dyn* have no target: unresolved
        pr = FakePr(symbols=[csym("f", sid="s1")], rels={"s1": rel(ref("f"), calls_out=out)}, impact=None)
        s = build_review_context(pr).data.symbols[0]
        self.assertEqual(len(s.callees), 1)
        self.assertEqual(s.unresolved_callees, 2)
        self.assertEqual(s.omitted_callees, 0)

    def test_callee_budget_is_reported(self):
        out = [call(f"g{i}", target=ref(f"g{i}")) for i in range(5)]
        pr = FakePr(symbols=[csym("f", sid="s1")], rels={"s1": rel(ref("f"), calls_out=out)}, impact=None)
        d = build_review_context(pr, max_callees=2).data
        self.assertEqual(len(d.symbols[0].callees), 2)
        self.assertEqual(d.symbols[0].omitted_callees, 3)
        self.assertTrue(d.truncated)

    def test_relationship_error_is_kept_apart_from_source(self):
        class BrokenRels(FakePr):
            def get_effective_relationships(self, symbol_id):
                raise NotFound("gone")
        pr = BrokenRels(symbols=[csym("f", sid="s1")], impact=None)
        s = build_review_context(pr).data.symbols[0]
        self.assertEqual(s.relationships_error, "NOT_FOUND")
        self.assertIsNone(s.source_error)                                    # the source still read fine
        self.assertEqual(s.source, "def f(): pass\n")

    def test_both_errors_are_reported_when_both_reads_fail(self):
        class BrokenRels(FakePr):
            def get_effective_relationships(self, symbol_id):
                raise NotFound("gone")
        pr = BrokenRels(symbols=[csym("f", sid="s1")], source_error=SourceUnavailable("no clone"), impact=None)
        s = build_review_context(pr).data.symbols[0]
        self.assertEqual((s.relationships_error, s.source_error), ("NOT_FOUND", "SOURCE_UNAVAILABLE"))


if __name__ == "__main__":
    unittest.main()
