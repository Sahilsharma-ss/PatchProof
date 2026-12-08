# Step 2B, Phase A: live validation of the retrieval layer against Supabase

Method: `backend/scripts/live_retrieval_check.py`, run against the database named by `DATABASE_URL`
(Supabase). Every statement ran in a `REPEATABLE READ, READ ONLY` transaction that was rolled back. No sessions
were created, no scan was run, no data was written. The destructive, mutation, benchmark and full integration
suites were not run against Supabase.

## Results (4 repositories in scope; all checks passed)

| Check | Result |
|---|---|
| Server / migration head | PostgreSQL 17.11; `alembic_version` = `0005` = the code's only head |
| Required columns, `PARTIAL` in `files_parse_status_check`, `pg_trgm` | present |
| Summary counts vs independent SQL counts (files, symbols, calls, imports) | equal for every repository |
| Snapshot commit, scan history length, parse-problem counts | equal to stored rows |
| Tree root file counts, outline vs file `symbol_count`, raw-call labelling, symbol search by name | consistent |
| Source (file range and symbol) at the indexed commit | `VERIFIED`, commit equals snapshot commit |
| Snapshot source probe (`check_source=true`) | available for all four |
| Authorization (service level): unlinked user, unknown id, non-integer id | `NotFound` / `InvalidArgument` |

Repositories and figures (files / symbols / calls / imports): CityMatch 30 / 46 / 376 / 82 (1 FAILED file, all calls
`PENDING`), ClubActivityManager 2 / 46 / 413 / 30, ShapesDemo 3 / 17 / 16 / 5. Two repository rows are named
CityMatch (GitHub ids `-1` and `1157658093`); they share one clone path. This is existing data and was not changed.

Not checked live: HTTP-level 401/404 behaviour (needs a login session; creating one writes to Supabase). It is
covered by the local integration suite and will be exercised in the browser with the user's own session.

## Differences between local PostgreSQL and Supabase

- Latency: `summary` takes about 750 ms on Supabase against about 100 ms locally (10 statements over a pooled
  connection, network round trips). Every other measured call is a few statements; budget about 70 ms per statement.
- Collation: Supabase `en_US.UTF-8`, local test database `en_IN`. Ordering of mixed-case and punctuation names is
  collation-dependent (documented in R2/R3); tests do not depend on it except where noted.
- The connection is a Supabase pooler on port 5432 with `sslmode=require`; local uses `DB_SSLMODE=disable`.
  `SET LOCAL statement_timeout` and `REPEATABLE READ, READ ONLY` worked through the pooler.
- Extensions: Supabase also has `vector`, `supabase_vault`, `pg_stat_statements`; retrieval uses only `pg_trgm`.

## Legacy snapshot pinning

All four indexed commits were present in their local clones but unpinned (indexed before pinning existed).
`backend/scripts/backfill_pins.py` (dry run by default, `--apply` writes one git ref per clone, reads the database
read-only) was applied: the four commits are now pinned under `refs/patchproof/indexed/`. Nothing in the database
changed. Any clone created on another machine needs the script run there; new scans pin automatically.

# Step 2B, Phase B: frontend integration

Scope: the existing React app now reads the retrieval API. No backend code changed in this phase. Reference
resolution, dependency graphs, AI agents, embeddings, PR review, hypotheses, sandboxing and test generation remain
visibly unavailable (the planned pages and disabled buttons are unchanged).

## What is connected

| Area | Where | Backend |
|---|---|---|
| Repository overview: files, symbols, raw calls/imports, parsing quality, languages, symbol kinds, resolution state, parsing problems, on-demand source availability, last scan | `ProjectOverview.jsx`, `components/retrieval/Stats.jsx` | `/summary`, `/snapshot?check_source=true` (only on click) |
| Knowledge Base explorer: lazy tree, file info, source viewer, symbol outline (nested), raw calls, imports, parse warnings | `pages/knowledge/KnowledgeBase.jsx` | `/tree`, `/file`, `/file/source`, `/file/symbols`, `/file/calls`, `/file/imports` |
| Symbol explorer: debounced search, mode/kind/language/test/path filters, pagination, detail, parameters, parent/children, language metadata, ambiguity list, source, raw calls, name-only call sites | `pages/knowledge/Symbols.jsx`, `components/retrieval/SymbolDetail.jsx` | `/symbols/search`, `/symbols/{id}`, `/symbols/by-name`, `/symbols/{id}/calls`, `/symbols/{id}/source`, `/references/call-sites` |
| Scan history and scan detail | `ProjectScans.jsx`, `ProjectScanDetail.jsx` | `/scans`, `/scans/{id}` |
| Snapshot information | `SnapshotCard.jsx` (Versions page) | `/snapshot`, `/summary` |

## Design decisions

- **Cache:** TanStack Query (new dependency, also `highlight.js`; dev: vitest, jsdom, testing-library). Every key is
  `["retrieval", repositoryId, generation, endpoint, ...args]`, where `generation = commit_sha@ready_at` of the
  onboarding status. A different repository or a newly published snapshot cannot reuse another's data; old
  generations are removed when the status changes; a rescan invalidates the repository's keys immediately; logout or
  a 401 clears the whole cache so the next user sees nothing of the previous one.
- **Stale requests:** query functions receive the AbortSignal, so navigating away cancels the request and results of
  superseded queries are ignored. Search keeps the previous page visible while the next loads.
- **Lazy loading:** a directory is requested only when opened (100 entries per page with "Load more"); source is read
  in 300-line windows; symbol source, raw calls and name-only call sites load on demand; the source-availability
  probe runs only when the button is clicked (a unit test found it firing on page load before this was fixed).
- **No business logic in the browser:** resolved/unresolved comes from the backend `resolved` flag; the UI never infers
  a relationship from a name. Filter options come from the repository's own counts.
- **Honesty labels:** references are badged "Raw · pending, not resolved", "Ambiguous · not verified", "External ·
  not verified", "Unresolved" or, only when the backend says `resolved`, "Resolved (...)". Name-only call sites carry a
  permanent warning and are never titled "callers". Source shows the indexed commit, integrity (matches / differs /
  not verified), requested versus returned lines, "line-granular" note, truncation, lossy decoding and PARTIAL warnings.
  Source errors (clone/object missing, shallow clone, path not in commit, binary, too large) render as an unavailable
  state; there is no working-tree fallback anywhere. Scan detail states plainly that problems shown are the current
  snapshot's, not per-scan results.
- **Syntax highlighting** is local (`highlight.js` core, Python/JS/TS/Java), builds React text segments rather than
  HTML (repository content cannot inject markup), and is split per line using the backend's line rule. A window that
  starts inside a block comment or string can be colored wrongly at its start.
- **Bundle:** the explorer and symbol pages are lazy-loaded, so the highlighter does not enlarge the main chunk.

## Verification

- `npm run lint` clean; `npm run build` succeeds; `npm test`: 59 tests in 7 files (overview and honest-unavailable
  states, source-availability on demand, rescan cache invalidation, lazy tree, source windows, requested/returned
  ranges, PARTIAL/FAILED warnings, truncation/lossy/mismatch notices, source-unavailable and binary states, raw
  reference labelling, name-only warning, debounce, pagination, filters, fuzzy minimum length, ambiguity selection,
  scan history/detail, repository switching and cache isolation, snapshot generation pruning, 401/404/500 handling,
  loading and empty states, line-splitting and highlighter safety).
- Backend regression suite was not affected (no backend changes in this phase); last full run 454 passed.
- **Not yet verified in a browser against the live backend.** The built-in browser has no signed-in session, and
  signing in with GitHub is the user's action. HTTP-level 401/404 behaviour against Supabase is therefore still
  covered only by the local integration suite. Demo mode (`VITE_API_MOCK=true`) has no retrieval mock, so retrieval
  pages show a "not found" error there.

## Known limitations

- Symbol search and the file tree are paged by offset (backend cap 10,000).
- No in-file text search and no jump-to-symbol line highlighting inside windows beyond the first window containing it.
- Frontend components are plain JSX with no type checking; backend contracts are documented in
  `backend/app/retrieval/schemas.py` and copied into fixtures by hand.

# Step 3, R9: live check of resolution and frontend integration of resolved relationships

Migration 0006 was applied to Supabase on 2026-12-04 and ClubActivityManager (the only Python repository) was rescanned.
The JavaScript resolver has not been started; JavaScript repositories stay `PENDING`.

## Live validation (read-only)

* `PYTHONPATH=. python3 scripts/live_retrieval_check.py` passed for all four repositories at migration head `0006`
  (ClubActivityManager: 2 files, 46 symbols, 413 calls, 30 imports; calls EXACT 7, EXTERNAL 194, UNRESOLVED 212).
* The new retrieval methods were called through `RetrievalService` against ClubActivityManager in a read-only transaction:
  summary coverage, callers, possible callers, callees, hierarchy, file dependencies and dependents, and call/import evidence
  for EXACT, EXTERNAL and UNRESOLVED references. Results were consistent with the stored rows (for example `Club` has one
  EXACT constructor caller, `manage_activities` splits its 36 calls into 1 resolved, 7 external, 15 unresolved and the rest
  by reason). The service layer was exercised, **not** the HTTP routes: no login session was created (that would write to Supabase).
* The frontend was rendered against the real JSON payloads of those calls in a throwaway test (overview coverage, all four symbol
  panels, evidence, file dependencies); all rendered without error. That test was not kept because it embeds repository content.

## What the frontend shows

| Where | What |
|---|---|
| Overview | "Reference resolution" card from `summary.resolution`: all six states for calls and imports, why references were not linked, the share classified, hierarchy edges, resolver version; the "Resolved references" metric now lists external, unresolved, pending and ambiguous counts beside the resolved count |
| Knowledge Base, symbol | on-demand cards: Callers (verified, filter exact/inferred, caveats, evidence), Possible callers (ambiguous, all candidates), Callees (resolved / external / not linked with reasons), Class hierarchy and overrides |
| Knowledge Base, file | new Dependencies tab (resolved files, external modules, ambiguous imports, unresolved by reason, pending; dependents and possible dependents) |
| Calls and Imports tables | every row shows its state and an "Evidence" toggle that loads the stored evidence document |
| Everywhere | one vocabulary: Resolved · exact, Resolved · inferred, Ambiguous, External, Unresolved, Pending (hover and a legend explain each) |

Honesty rules kept: only exact and inferred results are listed as callers, callees or dependencies; ambiguous results are shown
separately with every candidate and are labelled "not verified callers"; external references are never followed or called
verified; unresolved shows the recorded reason and is described as a limit of the analysis; pending is "not attempted", with the
language named when the summary says no resolver exists for it. A base class that is not resolved is shown as written, without a link.
The name-match search keeps its warning and now points to the verified callers.

## Verification and limits

`npm run lint` clean, `npm run build` succeeds, `npm test` 69 tests (10 new: laziness of the requests, exact versus inferred,
inferred caveats, evidence on demand, error with retry, ambiguity, callee grouping, hierarchy links, dependency groups, coverage).
Four older tests changed only because the badge wording changed on purpose ("Raw · pending, not resolved" is now "Pending").
**Not verified in a browser against the live backend** (sign-in with GitHub is the user's action). `classified_fraction` counts
external references as classified, so the card words it as "resolved or external", never as "resolved". Lists are capped by the
backend (resolved callees 200, external callees 100, subclasses and overrides 100); truncation is shown. Evidence documents are shown as stored JSON, not interpreted.
