"""
The initial-context additions: the author's intent, calling lines of callers too long to show,
same-target references summarised, impact one line per place.
(Naming unresolved calls was tried and dropped: on the L4 case bug09 it made the model fetch
the changed file again, 3 turns instead of 1, with the same finding.) No database, no network.
"""
import unittest
from types import SimpleNamespace as NS

from app.agents.context import builder
from app.agents.context.budget import ContextBudget
from app.agents.context.builder import CallerSource, InitialContext, _fetch_intent, _read_call_site
from app.agents.context.render import render_context
from app.agents.logic.tools import ToolBox
from app.retrieval.errors import SourceUnavailable
from app.retrieval.pr_metadata import PrCommit, PrMetadata, PrMetadataResult
from app.retrieval.pr_schemas import ImpactNodeOut, OverriddenReference
from app.retrieval.review_context import ReviewSymbol
from app.retrieval.schemas import SymbolRef
from tests.unit.agents.test_context_and_orchestration import PINS, SUMMARY, bundle
from tests.unit.agents.test_logic_agent import StubPinned

INTENT = PrMetadata(title="Add currency to pay", body="Callers now pass a currency.", author="dev", base_ref="main",
                    head_ref="feat/pay", commits=[PrCommit(sha="abc1234def", message="Add currency\n\nbody")], commits_total=1,
                    head_matches_layer=True)
GRAPH = [f"line {i}" for i in range(1, 201)]


def ctx_of(b, **kw):
    return InitialContext(pins=PINS, repository="acme/demo", summary=SUMMARY, bundle=b, budget=ContextBudget(max_tokens=20_000),
                          build_ms=5, **kw)


def ref(name, path="app.py", sid=None):
    return SymbolRef(symbol_id=sid or name, qualified_name=name, type="function", file_path=path, start_line=1)


class FakeFiles:
    """view.pr.get_file_source over in-memory files (line N of GRAPH reads 'line N')."""
    def __init__(self, files=None, error=None):
        self.files, self.error, self.calls = files or {"g.js": GRAPH}, error, []

    def get_file_source(self, path, start_line=None, end_line=None):
        self.calls.append((path, start_line, end_line))
        if self.error:
            raise self.error
        lines = self.files[path]
        end = min(end_line, len(lines))
        return NS(data=NS(text="".join(f"{x}\n" for x in lines[start_line - 1:end]), start_line=start_line, end_line=end,
                          total_lines=len(lines), truncated=end < (end_line or 0) and end < len(lines)))


class TestIntent(unittest.TestCase):
    def test_rendered_after_the_header_and_inside_the_context(self):
        text = render_context(ctx_of(bundle(1), intent=INTENT))
        self.assertLess(text.index("## Author's intent"), text.index("## Changed files"))
        self.assertIn("Author dev; feat/pay -> main", text)
        self.assertIn("Title: Add currency to pay", text)
        self.assertIn("Description: Callers now pass a currency.", text)
        self.assertIn("Commits: abc1234 Add currency", text)                 # first line of each message only

    def test_missing_intent_says_why_in_one_line(self):
        text = render_context(ctx_of(bundle(1), intent_error="NO_INSTALLATION"))
        self.assertIn("Author's intent: not available (no GitHub installation).", text)

    def test_newer_github_head_is_noted(self):
        stale = INTENT.model_copy(update={"head_matches_layer": False, "head_sha": "c" * 40})
        self.assertIn("GitHub's head is cccccccccccc, newer than the pinned head", render_context(ctx_of(bundle(1), intent=stale)))

    def test_a_failing_fetcher_never_stops_the_review(self):
        def boom(_pinned):
            raise RuntimeError("token")
        self.assertEqual(_fetch_intent(NS(pins=PINS), boom).error, "GITHUB_UNAVAILABLE")
        self.assertEqual(_fetch_intent(NS(pins=PINS), None).error, "NOT_REQUESTED")
        ok = _fetch_intent(NS(pins=PINS), lambda p: PrMetadataResult(metadata=INTENT))
        self.assertEqual(ok.metadata.title, "Add currency to pay")

    def test_stats_report_the_intent(self):
        s = ctx_of(bundle(1), intent_error="GITHUB_UNAVAILABLE").stats()
        self.assertEqual((s["intent"], s["intent_error"]), (False, "GITHUB_UNAVAILABLE"))


class TestCallSites(unittest.TestCase):
    def caller(self, lines):
        return CallerSource("c1", "getMaxFlow", "g.js", 59, 160, None, ["calc"], skipped="TOO_LONG", call_lines=lines)

    def test_one_call_line_with_two_lines_around_it(self):
        cs, view = self.caller([149]), NS(pr=FakeFiles())
        _read_call_site(view, cs)
        self.assertEqual(cs.call_site_start, 147)
        self.assertEqual(cs.call_site_text.splitlines(), ["line 147", "line 148", "line 149", "line 150", "line 151"])

    def test_close_calls_share_one_block_far_ones_show_the_first(self):
        cs = self.caller([150, 140])
        _read_call_site(NS(pr=FakeFiles()), cs)
        self.assertEqual((cs.call_site_start, len(cs.call_site_text.splitlines())), (138, 15))
        far = self.caller([10, 150])
        _read_call_site(NS(pr=FakeFiles()), far)
        self.assertEqual((far.call_site_start, len(far.call_site_text.splitlines())), (8, 5))

    def test_unreadable_or_unknown_call_line_keeps_the_old_behaviour(self):
        cs = self.caller([149])
        _read_call_site(NS(pr=FakeFiles(error=SourceUnavailable("no clone"))), cs)
        self.assertIsNone(cs.call_site_text)
        nolines = self.caller([])
        _read_call_site(NS(pr=FakeFiles()), nolines)
        self.assertIsNone(nolines.call_site_text)

    def test_caller_sources_record_call_lines_and_read_the_call_site_when_too_long(self):
        b = bundle(1)
        b.symbols[0].change = "CONTRACT_CHANGED"
        b.symbols[0].callers = [NS(caller=ref("getMaxFlow", "g.js", "c1"), line=149)]
        view = NS(pr=NS(get_symbol_source=lambda sid, context_lines=0: NS(data=NS(text="x\n" * 100, start_line=59, end_line=158,
                                                                                      truncated=False)),
                        get_file_source=FakeFiles().get_file_source))
        [cs] = builder._caller_sources(view, b, ContextBudget(max_tokens=20_000), deadline=float("inf"))
        self.assertEqual((cs.skipped, cs.call_lines, cs.call_site_start), ("TOO_LONG", [149], 147))

    def test_rendered_instead_of_not_shown_and_registered_as_seen(self):
        cs = self.caller([149])
        _read_call_site(NS(pr=FakeFiles()), cs)
        ctx = ctx_of(bundle(1), callers=[cs])
        text = render_context(ctx)
        self.assertIn("### Caller getMaxFlow in g.js (calls calc)", text)
        self.assertIn("The call (PR, lines 147-151; this file is unchanged, so base is identical):", text)
        self.assertIn("line 149", text)
        self.assertNotIn("Not shown", text)
        self.assertEqual((ctx.call_sites_shown, ctx.callers_shown), ([0], []))
        box = ToolBox(pinned=StubPinned(), count_tool_calls=lambda n: None)
        box.seed_from_context(ctx)
        self.assertIsNotNone(box.seen.locate("pr", "g.js", "line 149"))        # the agent may quote the call as evidence
        self.assertIsNotNone(box.seen.locate("base", "g.js", "line 149"))      # unchanged file: same in base
        self.assertIsNone(box.seen.locate("pr", "g.js", "line 120"))           # the rest of the caller was not shown


class TestCompaction(unittest.TestCase):
    def test_same_target_references_are_one_line_changed_ones_stay_separate(self):
        same = lambda n, line: OverriddenReference(kind="CALL", ref_id=f"r{line}", file_path="app.js", line=line, name=n,
                                                   base_resolution="EXACT", base_target=ref(n, "g.js", "old"), resolution="EXACT",
                                                   target=ref(n, "g.js", "new"))
        moved = OverriddenReference(kind="CALL", ref_id="rx", file_path="app.js", line=9, name="pay", base_resolution="EXACT",
                                    base_target=ref("pay", "a.js"), resolution="AMBIGUOUS", target=None)
        text = render_context(ctx_of(bundle(1, unattached_changed_references=[same("getMST", 255), same("getMaxFlow", 264), moved])))
        self.assertIn("- 2 reference(s) (2 call) in app.js still reach the same targets (only re-indexed by the PR; meaning "
                      "unchanged): `getMST` app.js:255, `getMaxFlow` app.js:264", text)
        self.assertIn("CALL `pay` at app.js:9: base EXACT -> pay; under the PR AMBIGUOUS", text)
        self.assertNotIn("target re-indexed by the PR", text)

    def test_impact_is_one_line_per_place_without_the_changed_symbols(self):
        node = lambda r, name, ch, st, d, seed=False: ImpactNodeOut(node_ref=r, channel=ch, node_kind="SYMBOL", state=st, is_seed=seed,
                                                                    distance=d, file_path="g.js", qualified_name=name, start_line=59)
        nodes = [node("s1", "calc", "BEHAVIOR", "IMPACTED", 0, True), node("s1", "calc", "CONTRACT", "IMPACTED", 0, True),
                 node("s2", "getMaxFlow", "BEHAVIOR", "IMPACTED", 1), node("s2", "getMaxFlow", "CONTRACT", "UNCERTAIN", 1)]
        b = bundle(1)
        b.impact_nodes, b.impact_available, b.impact_total = nodes, True, 4
        text = render_context(ctx_of(b))
        section = text.split("## Impact")[1]
        self.assertIn("1 place(s) beyond the 1 changed symbol(s)", section)
        self.assertIn("- d=1 getMaxFlow (g.js:59): BEHAVIOR IMPACTED, CONTRACT UNCERTAIN", section)
        self.assertNotIn("calc", section)
        self.assertEqual(section.count("getMaxFlow"), 1)


if __name__ == "__main__":
    unittest.main()
