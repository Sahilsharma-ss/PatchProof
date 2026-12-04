"""
Mutation check of the HTML / CSS / SQL / cross-language code (run by hand, not part of the suite):

    python3 -m tests.mutation.web_sql_mutations [--db]

Each mutation breaks one decision of the resolvers or extractors on purpose (an off-by-one rule, a dropped caveat, a swapped order). The unit, benchmark and
cross-language tests must fail; a mutation that SURVIVES is either a gap in the tests (add one) or a redundant guard (say so). `--db` also runs the incremental
differential tests for the mutations marked `db`. The source file is restored after every mutation.
"""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
UNIT = ["tests/unit/web", "tests/unit/sql", "tests/unit/cross", "tests/benchmarks/web_sql", "tests/unit/resolution/test_mixed_js_ts.py"]
DB = ["tests/integration/test_web_pipeline.py", "tests/integration/test_web_css_pipeline.py", "tests/integration/test_sql_pipeline.py",
      "tests/integration/test_cross_pipeline.py", "tests/integration/test_resolution_incremental_mixed.py"]

M = [  # (id, file, old, new, note, needs_db)
    ("url-case-mismatch", "app/resolution/web/urls.py", "        alt = [p for p in self.by_lower.get(rel.lower(), []) if p != rel]\n        if alt:", "        alt = []\n        if alt:", "case mismatch is a match", False),
    ("url-multiple-roots", "app/resolution/web/urls.py", "        if len(files) == 1:\n            return Lookup(\"FILE\", files, via=\"root_relative\"", "        if len(files) >= 1:\n            return Lookup(\"FILE\", files[:1], via=\"root_relative\"", "root-relative ambiguity linked", False),
    ("url-dir-index", "app/resolution/web/urls.py", "caveats + [\"directory_index_assumed\"]", "caveats", "directory index not flagged", False),
    ("url-base-href", "app/resolution/web/urls.py", "        if base_href is not None and not path.startswith(\"/\"):", "        if False:", "<base href> ignored", False),
    ("html-duplicate-id", "app/resolution/web/html_refs.py", "        if len(matches) > 1:\n            ev.step(\"duplicate\"", "        if len(matches) > 999:\n            ev.step(\"duplicate\"", "duplicate ids not ambiguous", False),
    ("html-templated", "app/resolution/web/html_refs.py", "            if doc.templated:\n                ev.downgrade(\"templated_document\")", "            if False:\n                ev.downgrade(\"templated_document\")", "templated documents not capped", False),
    ("html-labelable", "app/resolution/web/html_refs.py", "            if tag not in _LABELABLE or hidden:", "            if False:", "label of a non-labelable element accepted", False),
    ("html-dynamic", "app/resolution/web/html_refs.py", "        if r.dynamic and r.kind != \"HTML_ID_DECL\":", "        if False:", "dynamic URLs resolved", False),
    ("css-winner", "app/resolution/web/css_refs.py", "        if len({tuple(a.get(\"selectors\") or ()) for a in attrs}) != 1 or len({a.get(\"layer\") for a in attrs}) != 1:\n            return None", "        pass", "different selectors decided by the cascade", False),
    ("css-conditional", "app/resolution/web/css_refs.py", "        if a.get(\"conditions\"):\n            ev.downgrade(\"conditional_definition\")", "        if False:\n            ev.downgrade(\"conditional_definition\")", "conditional definitions exact", False),
    ("css-scope", "app/resolution/web/css_refs.py", "        if d.file_id not in declared:\n            ev.downgrade(\"cascade_scope_assumed\")", "        if False:\n            ev.downgrade(\"cascade_scope_assumed\")", "sibling-sheet definitions exact", False),
    ("css-external-font", "app/resolution/web/css_refs.py", "            return make_resolution(Outcome(\"EXTERNAL\", \"undeclared_family\"", "            return make_resolution(Outcome(\"UNRESOLVED\", \"undeclared_family\"", "system fonts unresolved", False),
    ("sel-not", "app/resolution/web/selectors.py", "{YES: NO, MAYBE: MAYBE, NO: YES}[r]", "{YES: YES, MAYBE: MAYBE, NO: YES}[r]", ":not does not invert", False),
    ("sel-descendant", "app/resolution/web/selectors.py", "        if comb == \" \":\n            p = self.doc.parent.get(e.symbol_id)\n            while p is not None:", "        if comb == \" \":\n            p = self.doc.parent.get(e.symbol_id)\n            while False:", "descendant combinator broken", False),
    ("sel-state", "app/resolution/web/selectors.py", "        if n in STATE_PSEUDOS or n.startswith(\"-\"):\n            return MAYBE", "        if n in STATE_PSEUDOS or n.startswith(\"-\"):\n            return YES", ":hover treated as certain", False),
    ("sel-nth", "app/resolution/web/selectors.py", "        return YES if rem == 0 and k >= 0 else NO", "        return YES if rem == 0 else NO", "nth-child ignores negative index", False),
    ("sel-edge-cap", "app/resolution/web/resolver.py", "MAX_EDGES_PER_SELECTOR = 50", "MAX_EDGES_PER_SELECTOR = 5000", "edge cap removed", False),
    ("sel-edge-state", "app/resolution/web/resolver.py", "            if r == MAYBE:\n                ev.downgrade(\"state_dependent\")", "            if False:\n                ev.downgrade(\"state_dependent\")", "state-dependent edges exact", False),
    ("sql-rename", "app/resolution/sql/model.py", "        reg.add(o.name_fold, o.schema_fold, Rec(pos, \"rename_out\", o, via, new_name))", "        pass", "rename does not retire the old name", False),
    ("sql-drop", "app/resolution/sql/model.py", "            reg.add(o.name_fold, o.schema_fold, Rec(pos, \"drop\", o, e))\n            if o.kind == \"table\":", "            if o.kind == \"table\":", "drop has no effect", False),
    ("sql-rollback", "app/resolution/sql/model.py", "            if a.get(\"tx_outcome\") == \"rolled_back\" or a.get(\"migration_section\") == \"down\":\n                continue", "            if a.get(\"migration_section\") == \"down\":\n                continue", "rolled-back statements applied", False),
    ("sql-order", "app/resolution/sql/model.py", "migrations.sort(key=lambda fm: (tuple(fm[1].get(\"order_key\") or [9]), fm[0].path))", "migrations.sort(key=lambda fm: fm[0].path)", "migrations ordered by text", False),
    ("sql-down", "app/resolution/sql/model.py", "            if mig and mig.get(\"direction\") == \"down\":\n                continue                                           # never applied", "            if False:\n                continue", "down migrations applied", False),
    ("sql-search-path", "app/resolution/sql/model.py", "        for sch in path:\n            for o in live:", "        for sch in []:\n            for o in live:", "search_path ignored", False),
    ("sql-column-ambiguity", "app/resolution/sql/resolver.py", "        if len(found) > 1:\n            return make_resolution(Outcome(\"AMBIGUOUS\", \"several_tables\", reason=\"ambiguous_column\"", "        if len(found) > 99:\n            return make_resolution(Outcome(\"AMBIGUOUS\", \"several_tables\", reason=\"ambiguous_column\"", "ambiguous column linked", False),
    ("sql-candidates-incomplete", "app/resolution/sql/resolver.py", "        if unknown:\n            if found:", "        if False:\n            if found:", "unknown candidate tables ignored", False),
    ("sql-dialect", "app/resolution/sql/model.py", "def compatible(a: str, b: str) -> bool:\n    return a == b or STANDARD in (a, b)", "def compatible(a: str, b: str) -> bool:\n    return True", "dialects mix", False),
    ("sql-cross-group", "app/resolution/sql/resolver.py", "            if not g.migrations:\n                ev.downgrade(\"cross_file_ordering_assumed\")", "            if False:\n                ev.downgrade(\"cross_file_ordering_assumed\")", "script-to-script ordering exact", False),
    ("sql-arity", "app/resolution/sql/resolver.py", "        return (required <= n <= len(ps)) or (variadic and n >= required)", "        return True", "arity ignored", False),
    ("cross-no-doc", "app/resolution/cross/dom.py", "    if how == \"all\":\n        ev.downgrade(\"no_known_document\")\n    if r.extra.get(\"library\"):", "    if r.extra.get(\"library\"):", "unloaded script cap removed (query)", False),
    ("cross-classlist", "app/resolution/cross/dom.py", "    ev.downgrade(\"applied_at_run_time\")", "    pass", "classList links exact", False),
    ("cross-plain", "app/resolution/cross/dom.py", "    if len(plain) == 1:\n        return make_resolution(Outcome(\"LINK\", \"plain_class_rule\"", "    if False:\n        return make_resolution(Outcome(\"LINK\", \"plain_class_rule\"", "plain definition not preferred", False),
    ("cross-module-global", "app/resolution/cross/dom.py", "        if module_only:\n            ev.step(\"module_script_only\"", "        if False:\n            ev.step(\"module_script_only\"", "module scripts exported to window", False),
    ("cross-orm-implicit", "app/resolution/cross/data.py", "        if not explicit:\n            ev.downgrade(\"naming_strategy_assumed\")", "        if False:\n            ev.downgrade(\"naming_strategy_assumed\")", "implicit table name exact", False),
    ("cross-sql-final", "app/resolution/sql/resolver.py", "        others = [g for g in self.model.groups if self.model._group_dialect_ok(g, dialect)]\n        c = RefCtx(r, f, dialect, None, others, INF, ev)", "        others = [g for g in self.model.groups if self.model._group_dialect_ok(g, dialect)]\n        c = RefCtx(r, f, dialect, None, others, (0, 0, 0), ev)", "embedded SQL sees the first statement only", False),
    ("css-mask-urls", "app/services/parser/extractors/css_extractor.py", "    out = bytearray(data)\n    n, i = len(data), 0", "    return data\n    out = bytearray(data)\n    n, i = len(data), 0", "unquoted url() makes files PARTIAL", False),
    ("sql-cte", "app/services/parser/extractors/sql/dml.py", "            if not parts.get(\"schema\") and not parts.get(\"database\") and scope.has_cte(", "            if False and not parts.get(\"schema\") and not parts.get(\"database\") and scope.has_cte(", "CTE does not shadow a table", False),
    ("sql-escape-positions", "app/services/parser/extractors/sql/builder.py", "        line, col = self.fixed_pos if self.fixed_pos is not None else self.pos(off)", "        line, col = self.pos(off)", "approximate positions ignored (embedded)", False),
    ("html-implicit-label", "app/services/parser/extractors/html_extractor.py", "            if el.tag != \"label\" or el.attrs.get(\"for\", \"\").strip():\n                continue", "            if True:\n                continue", "implicit labels dropped", False),
    ("js-classlist", "app/services/parser/extractors/crosslang/js_facts.py", "_CLASSLIST_OPS = {\"add\", \"remove\", \"toggle\", \"contains\", \"replace\"}", "_CLASSLIST_OPS = {\"remove\", \"toggle\", \"contains\", \"replace\"}", "classList.add not extracted", False),
    ("incr-stage-a", "app/resolution/service.py", "        if stage_a and cls.handles_references:", "        if False and cls.handles_references:", "reference stage A removed (missing script appears)", True),
    ("incr-implicit", "app/resolution/service.py", "            for src, targets in resolver.implicit_dependencies().items():\n                deps.deps[src] |= targets", "            pass", "implicit dependencies ignored", True),
    ("incr-ctx", "app/resolution/service.py", "        ctx_changed = changed_ids & view.context_file_ids", "        ctx_changed = set()", "context changes do not seed the closure", True),
]


def run(ids: list[str], files: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider", *files], cwd=BACKEND, capture_output=True, text=True,
                          env={**__import__("os").environ})


def main(argv: list[str]) -> int:
    use_db = "--db" in argv
    caught = survived = skipped = 0
    rows = []
    for mid, rel, old, new, note, needs_db in M:
        if needs_db and not use_db:
            skipped += 1
            continue
        path = BACKEND / rel
        src = path.read_text()
        if src.count(old) != 1:
            rows.append((mid, "BAD-PATCH", f"{src.count(old)} occurrence(s) of the text to replace in {rel}"))
            continue
        path.write_text(src.replace(old, new))
        try:
            t = time.time()
            res = run([], DB if needs_db else UNIT)
            status = "caught" if res.returncode != 0 else "SURVIVED"
            first = next((l for l in res.stdout.splitlines() if l.startswith("FAILED")), "")
            rows.append((mid, status, f"{note}  [{time.time() - t:.0f}s] {first[:110]}"))
        finally:
            path.write_text(src)
        caught += status == "caught"
        survived += status == "SURVIVED"
    for r in rows:
        print(f"{r[1]:9} {r[0]:26} {r[2]}")
    print(f"\n{caught} caught, {survived} survived, {skipped} skipped (need --db)")
    return 1 if any(r[1] == "BAD-PATCH" for r in rows) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
