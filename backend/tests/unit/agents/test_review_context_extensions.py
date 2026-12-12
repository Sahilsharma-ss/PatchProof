"""Review extensions of build_review_context (before/after source, changed references, risk order, deadline). No database."""
import time
import unittest
from types import SimpleNamespace as NS

from app.retrieval.errors import InvalidArgument, SourceUnavailable
from app.retrieval.pr_schemas import ChangedSymbol, OverriddenReference
from app.retrieval.review_context import build_review_context
from tests.unit.retrieval.test_review_context import FakePr, cfile, ref, rel


def csym(name, change, sid=None, base=None, path="a.py", line=1):
    return ChangedSymbol(path=path, change=change, qualified_name=name, symbol_type="function", symbol_id=sid,
                         base_symbol_id=base, start_line=line)


def oref(i, base_target=None, target=None):
    return OverriddenReference(kind="CALL", ref_id=f"r{i}", file_path="b.py", line=i, name="f", base_resolution="EXACT",
                               base_target=base_target, resolution="EXACT", target=target)


class FakePrRefs(FakePr):
    def __init__(self, refs=(), **kw):
        super().__init__(**kw)
        self.refs = list(refs)

    def list_overridden_references(self, limit=None):
        return NS(data=self.refs, page=self._page(self.refs, limit))


class FakeBase:
    def __init__(self, error=None):
        self.calls, self.error = [], error

    def get_symbol_source(self, symbol_id, context_lines=None):
        self.calls.append(symbol_id)
        if self.error:
            raise self.error
        return NS(data=NS(text="def f(old): pass\n", start_line=3, end_line=3, truncated=False))


class TestBaseSource(unittest.TestCase):
    def test_changed_symbols_get_their_main_source_and_added_ones_do_not(self):
        pr = FakePrRefs(symbols=[csym("f", "CONTRACT_CHANGED", sid="s1", base="b1"), csym("n", "ADDED", sid="s2")],
                        rels={"s1": rel(ref("f", sid="s1")), "s2": rel(ref("n", sid="s2"))})
        base = FakeBase()
        d = build_review_context(pr, base=base).data
        f, n = {s.qualified_name: s for s in d.symbols}["f"], {s.qualified_name: s for s in d.symbols}["n"]
        self.assertEqual(base.calls, ["b1"])                                 # only the base id, only for changed symbols
        self.assertEqual((f.base_source, f.base_source_start_line), ("def f(old): pass\n", 3))
        self.assertEqual(f.source, "def f(): pass\n")
        self.assertIsNone(n.base_source)

    def test_without_base_nothing_changes(self):
        pr = FakePrRefs(symbols=[csym("f", "BODY_CHANGED", sid="s1", base="b1")], rels={"s1": rel(ref("f", sid="s1"))})
        self.assertIsNone(build_review_context(pr).data.symbols[0].base_source)

    def test_a_base_source_error_is_reported_per_symbol(self):
        pr = FakePrRefs(symbols=[csym("f", "BODY_CHANGED", sid="s1", base="b1")], rels={"s1": rel(ref("f", sid="s1"))})
        s = build_review_context(pr, base=FakeBase(SourceUnavailable("CLONE_MISSING"))).data.symbols[0]
        self.assertIsNone(s.base_source)
        self.assertTrue(s.base_source_error)
        self.assertEqual(s.source, "def f(): pass\n")                        # the head source is unaffected


class TestChangedReferences(unittest.TestCase):
    def test_references_attach_to_their_symbol_and_the_rest_are_unattached(self):
        pr = FakePrRefs(symbols=[csym("f", "CONTRACT_CHANGED", sid="s1", base="b1")], rels={"s1": rel(ref("f", sid="s1"))},
                        refs=[oref(1, base_target=ref("f", sid="b1")), oref(2, target=ref("f", sid="s1")),
                              oref(3, base_target=ref("other", sid="zz"))])
        d = build_review_context(pr, include_changed_references=True).data
        self.assertEqual([r.ref_id for r in d.symbols[0].changed_references], ["r1", "r2"])
        self.assertEqual([r.ref_id for r in d.unattached_changed_references], ["r3"])
        self.assertEqual(d.changed_references_total, 3)

    def test_per_symbol_budget_is_counted_and_marks_truncation(self):
        pr = FakePrRefs(symbols=[csym("f", "CONTRACT_CHANGED", sid="s1", base="b1")], rels={"s1": rel(ref("f", sid="s1"))},
                        refs=[oref(i, base_target=ref("f", sid="b1")) for i in range(5)])
        d = build_review_context(pr, include_changed_references=True, max_changed_references=2).data
        s = d.symbols[0]
        self.assertEqual((len(s.changed_references), s.omitted_changed_references), (2, 3))
        self.assertTrue(d.truncated)

    def test_off_by_default(self):
        pr = FakePrRefs(symbols=[], refs=[oref(1)])
        self.assertIsNone(build_review_context(pr).data.changed_references_total)


class TestOrderAndDeadline(unittest.TestCase):
    def test_risk_order_puts_contract_changes_and_removals_first(self):
        syms = [csym("a", "ADDED", sid="s1", path="a.py"), csym("b", "BODY_CHANGED", sid="s2", base="b2", path="b.py"),
                csym("c", "CONTRACT_CHANGED", sid="s3", base="b3", path="c.py"), csym("r", "REMOVED", base="b4", path="d.py")]
        pr = FakePrRefs(symbols=syms, rels={f"s{i}": rel(ref(f"x{i}", sid=f"s{i}")) for i in range(1, 4)})
        names = [s.qualified_name for s in build_review_context(pr, order="risk", max_symbols=4).data.symbols]
        self.assertEqual(names, ["c", "r", "b", "a"])
        self.assertEqual([s.qualified_name for s in build_review_context(pr, order="risk", max_symbols=2).data.symbols], ["c", "r"])
        with self.assertRaises(InvalidArgument):
            build_review_context(pr, order="random")

    def test_a_passed_deadline_omits_symbols_and_says_so(self):
        pr = FakePrRefs(symbols=[csym("f", "BODY_CHANGED", sid="s1"), csym("g", "BODY_CHANGED", sid="s2", path="b.py")],
                        rels={"s1": rel(ref("f", sid="s1")), "s2": rel(ref("g", sid="s2"))}, files=[cfile("a.py")])
        d = build_review_context(pr, deadline=time.monotonic() - 1).data
        self.assertEqual((d.symbols, d.omitted_for_time, d.omitted_symbols), ([], 2, 2))
        self.assertTrue(d.truncated)
