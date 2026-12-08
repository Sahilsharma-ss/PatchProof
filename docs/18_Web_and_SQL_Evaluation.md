# 18. Web and SQL evaluation (phase V1)

Scope: HTML, CSS, SQL (standard, MySQL, PostgreSQL) and the cross-language resolvers of docs/17. Everything below was measured
on one machine (macOS, local PostgreSQL); numbers are indicative, not a guarantee. Nothing was pushed, merged or applied to Supabase.

## 1. Tier A: hand-labelled fixtures (regression gate, not an accuracy figure)

5 fixture projects, 68 labels, written by the same author as the resolvers, so they prove "does not regress", not "is accurate".
Result: 0 wrong links, 0 over-links, 0 missed, 0 misclassified. A name-only baseline (any name found anywhere is a link) on the same
labels: 29 correct links, 11 missed, 6 over-links. Gate: `tests/benchmarks/web_sql/test_web_sql_gate.py`.

## 2. Tier B: blind evaluation on real permissively licensed repositories

Manifest (licence, URL, commit): `tests/benchmarks/web_sql/tier_b_data/manifest.json`.

| Repository | Licence | Commit | Scope |
|---|---|---|---|
| spring-projects/spring-petclinic | Apache-2.0 | 1a87d29 | whole repo (HTML templates, CSS, 3 SQL dialect dirs, Java ORM) |
| pallets/flask | BSD-3-Clause | 49943b5 | whole repo (Jinja templates, tutorial SQL, examples) |
| h5bp/html5-boilerplate | MIT | 257742f | whole repo (only 6 reference sites) |
| tastejs/todomvc | MIT | ff43b02 | 5 examples (jquery, javascript-es5/es6, backbone, lit), no node_modules/dist |

Method. The engine resolved each repository. A seeded (seed 7) stratified sample was drawn: 6 sites per (repository, reference kind,
resolver status) stratum, 266 sites in all (`sheet.json`). Three labeller agents each labelled a third without seeing engine output
(`key.json` was kept outside their reach), following `PROTOCOL.md`; a fourth labelled the first 50 sites again.
The sample is stratified, so rates below describe the sample, not the population; rare outcomes are over-represented.

Agreement between the two labellers on the 50 duplicated sites: 50/50 on link / non-link and 50/50 on target. This is NOT evidence
of label quality: both are the same model family under the same protocol and share its blind spots. It shows only that the protocol is
unambiguous enough to be applied consistently. No human labelled any site.

Headline (266 sites): correct link 106, correct non-link 99, missed 37, over-link 21, wrong link 3.

| View | Sites | Link precision | Link recall |
|---|---|---|---|
| All kinds | 266 | 0.815 | 0.726 |
| Without HTML_ID_DECL | 242 | 0.953 | 0.732 |
| Without HTML_ID_DECL and HTML_LABEL_FOR | 229 | 0.989 | 0.718 |

Why the exclusions are shown: HTML_ID_DECL is the engine's self-referential "declaration" record (it resolves to the element itself,
EXACT); the protocol asked labellers for a target that *uses* the id, so 19 of the 24 "errors" are a definition mismatch between engine
and protocol, not resolver mistakes (3 "wrong links" are the same element named in a different notation). HTML_LABEL_FOR over-links are
implicit label-wraps-input associations (valid under the HTML spec) that labellers read as "no `for` attribute". Treat the first row as
the honest worst case and the second as the figure for resolver-meaningful kinds; the exclusions were chosen after seeing the errors,
which is a bias in the second and third rows.

### Real failures (what the 37 misses and remaining over-links are)

1. SQL across dialect directories (13 misses, spring-petclinic): `data.sql` in `db/postgres` refers to tables defined identically in
   `db/h2`, `db/mysql` and `db/postgres`; the engine reports AMBIGUOUS (`multiple_providers`). Labellers chose the same-directory schema.
   Not implemented: preferring the nearest directory would be a heuristic that is right here and wrong for repos that share a schema
   across directories. Open (backlog P2).
2. Template-engine expressions (10 misses, flask): `href="{{ url_for('index') }}"` is `dynamic_value`. Resolving it needs Jinja plus
   Flask route knowledge. Out of scope; deliberately UNRESOLVED.
3. Template inheritance (6 misses, flask): scripts in `xhr.html` look up ids declared in `base.html` that it extends via Jinja
   `{% extends %}`; the engine does not model template inheritance (`id_not_found` / `no_static_match`). Open (backlog P2).
4. CSS custom properties (6 misses, spring-petclinic's Bootstrap-derived stylesheet): the property is declared in several rules of the
   same file, so the engine reports AMBIGUOUS (`competing_definitions`) while labels name the file. Granularity difference; the
   cascade-aware answer is the conservative one.
5. `DROP TABLE IF EXISTS user; CREATE TABLE user ...` (2 misses, flask schema.sql): the DROP precedes the CREATE in replay order, so
   the table does not exist yet (`object_not_found`). Defensible under replay semantics; labellers linked to the later CREATE.
6. One over-link: `JS_DOM_QUERY '.todo-list'` in a Backbone view, INFERRED to the page's `ul`; the labeller said the query is scoped to a
   view element. Single instance, not analysed further.

Fixed because of Tier B: an inline `<script>` containing a class with methods or a nested function made the HTML extractor loop forever
(descendants were re-attached to the list being iterated), hanging the scan of pallets/flask. Regression test:
`tests/unit/web/test_html_extractor.py::test_inline_script_with_nested_symbols_terminates_and_keeps_the_tree`. Neither the fixtures nor
the 24-seed differential tests contained that shape, which is the argument for evaluating on real code.

### Caveats

- Model-agent labels, no human adjudication; same model family for all four labellers; one protocol written by the engine's author.
- Stratified sample of 266 sites over 4 repositories (one of which has 6 sites); no confidence intervals computed; small per-kind counts.
- No Vite/React or TSX project and no MySQL/PostgreSQL-specific migrations framework (Flyway/Alembic) repository was included, so JSX/CSS-module
  and migration-ordering behaviour are covered by Tier A and unit tests only.
- Exclusion choices in the second and third table rows were made after inspecting errors.
- Reproduce: re-clone each repository at the recorded commit, point `manifest.json` paths at the clones, run
  `python3 -m tests.benchmarks.web_sql.tier_b score MANIFEST OUTDIR labels.json` (needs `sheet.json` and `key.json` beside it). Re-sampling
  needs the same clones; the sample depends on parser/resolver versions.

## 3. Mutation testing

`tests/mutation/web_sql_mutations.py`: 43 deliberate faults in resolver code (matcher, cascade, schema replay, search_path, context
seeding, incremental invalidation). Unit level: 39 caught, 1 survived (`cross-sql-final`, an equivalent mutation: the changed value is
unused when the host file has no schema group). Database level (incremental-vs-full differential): 3 of 3 caught (`incr-stage-a`,
`incr-implicit`, `incr-ctx`). Disabling context-change seeding is caught by 5 of the 16 mixed JS/TS differential seeds, so the other 11
seeds do not exercise it; treat that suite as necessary, not sufficient.

Incremental-vs-full differential tests pass on seeds: HTML 10, HTML+CSS 16, SQL 20, mixed JS/TS 16, cross-language 24.

## 4. Performance and memory

`tests/perf/web_sql_perf.py 500`: 640 files (504 HTML pages, 4 CSS files of 800 rules, 134 SQL migrations, 1 JS, 1 Python), 25,466
symbols, 10,231 entity references. Python allocation peaks via tracemalloc (which itself slows the run); process peak RSS 551 MB.

| Step | Wall time | Peak Python allocations |
|---|---|---|
| scan (parse + persist + analyze) | 65.7 s | 171 MB |
| full resolution | 14.6 s | 106 MB |
| incremental, nothing changed | 4.9 s | 77 MB |
| incremental, edit shared stylesheet | 23.4 s (parse 5.9, persist 1.0, resolve 16.4) | 218 MB |
| incremental, edit last migration | 11.8 s (parse 5.6, persist 0.5, resolve 5.5) | 186 MB |

Findings, not hidden: (a) persistence dominates the scan (parse is roughly 6 s of 66 s); (b) editing one shared stylesheet marks the
whole web layer dirty (504 of 504 files, though a quarter of pages link it) and 506 of 640 cross-language files; editing a migration
marks 122 of 134 SQL files and 508 cross files dirty. Invalidation is correct (differential tests) but coarse. (c) "nothing changed"
still costs 4.9 s. Open (backlog P2). Single run, single machine; no repetitions, so no variance figure.

## 5. Regression suites

Backend full suite before the last fixes: 1282 passed, 1 failed (JSX element count in `symbol_count`, fixed; file re-run 27/27). Frontend:
lint clean, 78 vitest tests pass, production build succeeds. The final full backend run is recorded in docs/17 section 10.
