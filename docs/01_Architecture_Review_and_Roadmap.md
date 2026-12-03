# PatchProof — Architecture Review & Development Roadmap

Date: 2026-12-02 · Basis: the actual source tree on `main` (including uncommitted work), `README.md`, `Database_Creation_and_Verification_Codes` (SQL), SQLAlchemy models, Alembic migrations.
Everything below marked **[verified]** was read in code. Anything marked **[unverified]** needs a check against the live Supabase DB (I did not touch `.env` or connect to the database).

---

## 1. Where the project actually is

### 1.1 Basic architecture, as implemented

```
React/Vite (App.jsx)                         <- exists, early
      |
FastAPI (app/main.py)
  ├─ routes/auth.py          GitHub OAuth, sessions in an in-memory dict (user_sessions = {})
  ├─ routes/repositories.py  list installation repos, git clone into workspaces/<owner>/<repo>
  └─ services/
       ├─ github_app.py          GitHub App JWT + installation tokens
       ├─ parser/                ParserManager → 4 extractors (py 2.5k LOC, java 1.2k, js 1.6k, ts 0.4k) → FileInfo/SymbolInfo
       ├─ row_mapper.py          FileInfo → dict rows (pure, tested)
       ├─ repository_persistence.py   dict rows → Postgres (incremental by content_hash, per-file savepoints)
       ├─ parse_stage.py         scan orchestration: ScanHistory + RepositoryVersion bookkeeping, run_scan_job()
       └─ repository_pipeline.py 9-line stale duplicate (see §2)
      |
SQLAlchemy models + Alembic  ->  Supabase Postgres (shared, repo_id-scoped)
```

**Genuinely good decisions already made** (keep them):

* Parser → intermediate objects → mapper → persistence is cleanly layered; the parser knows nothing about the DB. This matches your principle #4.
* Composite foreign keys `(repo_id, file_id) → files(repo_id, file_id)` on symbols, calls, imports, etc. make cross-repository contamination impossible at the database level, not just in application code. This is the strongest part of the schema.
* Incremental persistence: unchanged files are skipped by `content_hash`; each file persists inside a savepoint so one bad file does not poison the scan; a failed-parse file never overwrites good data.
* `parser_symbol_id` + a unique partial index gives stable symbol identity across rescans.
* Unresolved references are stored, not dropped.
* `extra JSONB` absorbs language-specific details without schema churn.

### 1.2 Status against your roadmap

| Roadmap item | Status | Evidence |
|---|---|---|
| GitHub App + clone | Done | `github_app.py`, `/api/repositories/{id}/clone` |
| Parsers (Py/JS/TS/Java) | Done, large | extractors; `test_advanced.py`, sample files |
| Schema (shared multi-repo) | Done in Supabase | SQL file + models |
| ORM models + Alembic | Mostly | 14 models, 2 migrations (see drift, §2) |
| Persistence | Written, unit-tested with mocks | `tests/unit/*` — I could not run them: `pytest` is not installed in this environment |
| **Clone → scan → DB wiring** | **Not done** | `clone_repository` never touches the DB or `run_scan_job` |
| Users/repos rows written on login/clone | **Not done** | `auth.py` has no DB access; `repositories`/`users` tables are only seeded by hand |
| **Reference resolution (call graph)** | **Not done** | nothing writes `relationships` or fills `function_calls.target_symbol_id` |
| Retrieval engine | Not started | |
| PR webhook / PR-RKB overlay | Not started (no schema either) | |
| Agents, tests, sandbox, evidence, report | Not started | |

So you are at **Phase 1, ~65% complete**. The hardest *parsing* work is done; the remaining Phase 1 work is wiring and *resolution*, and resolution is what makes the RKB valuable.

---

## 2. Concrete problems found (fix before building on top)

Ordered by how much they will hurt you.

1. **Status values contradict the database constraints. [verified in SQL, live DB unverified]**
   `parse_stage.py` writes `scan_status="RUNNING"` and `"COMPLETED_WITH_ERRORS"` onto `repository_versions`. The SQL defines `valid_version_status CHECK (… 'PENDING','IN_PROGRESS','COMPLETED','FAILED')` and `active_version_must_be_completed CHECK (is_active = FALSE OR scan_status = 'COMPLETED')`. The first scan will either fail the CHECK or, worse, you will loosen the constraint and silently lose the "only a clean scan can be active" guarantee. **Decision needed:** is a scan with some failed files allowed to become the active version? My recommendation: yes, but record it as `COMPLETED` + a `files_failed` counter, and make the CHECK enumerate the statuses you really use.
2. **`repository_pipeline.py` is dead and wrong.** It calls `persist_parse_result(db, repository_version, result)` but the function signature is `(db, repo_id, result, workspace_root, …)`. `parse_stage.py` supersedes it. Delete it.
3. **No call-graph resolution exists.** `function_calls.target_symbol_id` is never populated and `relationships` is never written, so `get_callers`, `get_callees` and impact analysis — the whole point of the RKB in your own description — cannot work yet. Only raw call sites and a few "unresolved names" are stored.
4. **Clone does not register anything.** No `users`/`repositories`/`user_repositories` upsert, no scan trigger, no version row. Sessions live in a process-local dict, so a server restart logs everyone out and it cannot work with more than one worker.
5. **Workspace path is `workspaces/<owner>/<repo>`**, but your description says `user_id/repo_id`. With the shared-repository design, two users connecting the same repo hit `409 already cloned`. Key the clone by `repo_id` (one shared clone per repository, not per user).
6. **Schema is not reproducible from the repo.** `imports`, `function_calls`, `parameters`, `variables` are not created by the SQL file, and the only Alembic migrations *add columns* (`extra`, `parser_symbol_id`) with no baseline. A teammate cannot rebuild the DB. Also ORM models declare `ForeignKey("repositories.repo_id")` without `ondelete="CASCADE"` while the SQL used `ON DELETE CASCADE` — deleting a repository will behave differently depending on which one created the DB. Generate a baseline migration from the live schema and diff it.
7. **`repository_database_registry` contradicts the design.** It describes a database *per repository* (`rkb_repo_001`), but the implemented architecture is shared tables. Keep it only if you truly plan physical per-repo DBs; otherwise remove it so nobody builds on it.
8. **Hygiene.** `requirements.txt` lacks `alembic`, a Postgres driver, and `tree-sitter*`; stray file `backend/has_error:`; `project_structure.txt`, `dry_run_parse.py`, `backend/package*.json` (why does a Python backend have npm files?) are untracked. A real private key sits in `backend/secrets/` — it is correctly git-ignored, but confirm it was never committed (`git log --all -- backend/secrets`) and rotate it if there is doubt.
9. **README is describing a different project.** It says SQLite, Streamlit, Python `ast`, OpenAI — while the code is Postgres, React, Tree-sitter. The README is the first thing an evaluator reads; update it.
10. **No tests for the DB layer against a real Postgres.** Unit tests mock the session. The composite FKs, savepoints, and `begin_nested` behaviour are exactly what mocks cannot validate.

---

## 3. Recommended architecture changes

These are additions, not rewrites.

### 3.1 Add a resolution stage between "persist" and "ready"

```
parse → persist raw facts → RESOLVE → (index) → mark version ACTIVE
```

Resolution is deterministic code (principle #8), per language, and works only from rows already in the DB:

* Imports → target file (`relationships` type `IMPORTS`), using `candidate_modules`/`resolved_module` the extractors already emit.
* Calls → `function_calls.target_symbol_id`, with a **confidence** (`EXACT` — same-file/imported name; `INFERRED` — unique method name in the repo; `AMBIGUOUS` — multiple candidates; `UNRESOLVED`). Do not guess; ambiguity is information the agents should see.
* Inheritance (`base_classes` in `extra`) → `INHERITS` edges. Containment is already `parent_symbol_id`.
* Tests → `TESTS` edges (test file/function calls or imports a symbol). Needs `files.is_test`.

Honest limitation to state in your report: Tree-sitter is syntactic. `obj.method()` on a dynamically-typed receiver is often not resolvable without type inference. Measure your resolution rate on real repos and report it rather than claiming a complete graph.

### 3.2 Introduce *snapshots* so the PR overlay is a schema feature, not an afterthought

Your Main-RKB + temporary-PR-RKB idea is correct, and it is cheaper to design in now than to retrofit. See Report 2 for the full design. In one line: every content row belongs to a `snapshot`; there is one long-lived `MAIN` snapshot per repo and a small `PR` snapshot containing only changed files; an "effective view" resolves path-by-path (PR row wins, else MAIN row, deleted paths hidden).

### 3.3 Make retrieval a service with a stable interface

`RepoContext(repo_id, snapshot)` exposing exactly your planned tools (`get_symbol`, `get_callers`, `get_callees`, `get_file_dependencies`, `search_repository`, `get_related_tests`, …). Agents never write SQL; the service enforces `repo_id` scoping and the snapshot overlay in one place. Source code text is read from git at the snapshot's commit using stored line ranges (not duplicated in the DB).

### 3.4 Authorization in one choke point

Supabase RLS does not protect you when the backend connects with a privileged role — which it does here. So: every request resolves `user → allowed repo_ids` from `user_repositories` once, and all repository queries go through a repo-scoped accessor that requires a verified `repo_id`. Write a test that a user without membership gets nothing.

### 3.5 Move scanning off the request thread

`BackgroundTasks` first (fine for now; `run_scan_job` already owns its session and is shaped for this). A real queue (RQ/Celery/Arq) is a Phase 8 concern — do not add it yet (principle #18). But the scan must be idempotent and must not run twice concurrently for one repo (use `SELECT … FOR UPDATE` on the repo or a unique "one RUNNING scan per repo" partial index).

---

## 4. Step-by-step plan

Each step has a "done when" test so you can validate before moving on (your principle #19). Sizes are rough guesses for a 3-person student team, not commitments.

### Step 0 — Stabilize the base (≈1–2 days)
* Resolve the status-value contradiction (§2.1); decide on the status vocabulary and write it in one place (a Python `Enum` + the SQL CHECK).
* Delete `repository_pipeline.py`; remove `has_error:`; add missing dependencies to `requirements.txt`; commit the untracked work in logical commits (models/migrations, parser, persistence, tests).
* Generate an Alembic **baseline** from the live DB; run `alembic check`/autogenerate and confirm zero drift.
* **Done when:** a fresh empty Postgres + `alembic upgrade head` yields the same schema as Supabase.

### Step 1 — Wire connect → clone → scan → DB (≈3–4 days)
* On login: upsert `users`. On clone: upsert `repositories` + `user_repositories`, then create the version row and enqueue `run_scan_job`.
* Clone path `workspaces/<repo_id>`; if already cloned, `git fetch` + checkout default branch instead of returning 409; link the new user to the existing repo.
* Replace the in-memory `user_sessions` with signed cookie sessions or DB-backed sessions.
* `GET /api/repositories/{id}/status` returning scan state and counts.
* **Done when:** connecting CityMatch from the UI produces rows in every table, with counts equal to a direct `ParserManager` run; a second user connecting it creates no duplicate rows.

### Step 2 — Validate persistence against real Postgres (≈2 days)
* Integration tests on a throwaway Postgres (Docker or a Supabase branch): full scan, **idempotent rescan (0 changes)**, edit-one-file rescan, delete-a-file, a file that fails parsing, repo isolation (two repos with identical paths).
* Record baseline numbers: files, symbols, calls, scan time, rows per second.
* **Done when:** all of the above pass and rescanning an unchanged repo touches zero rows.

### Step 3 — Resolution stage (≈1–2 weeks; the hard part)
* Start with **Python only**, resolve imports → files, then calls → symbols with confidence levels. Add JS/TS/Java after Python is measured.
* Evaluation: hand-label ~100 call sites from 2–3 repos; report resolution precision/recall per confidence tier. This number is a legitimate result for your report.
* **Done when:** `get_callers(applyDiscount)` on a known repo returns the right set, and ambiguous calls are marked, not silently linked.

### Step 4 — Retrieval service + API (≈1 week)
* Implement the tool interface of §3.3 on the main snapshot only. Add name/qualified-name search (`pg_trgm`) and impact analysis (recursive CTE, depth-limited, cycle-safe).
* **Done when:** an impact query for a changed function returns callers up to depth N in <100 ms on your largest test repo (measure and record).

### Step 5 — Snapshots, webhook, PR overlay (≈2 weeks)
* Migration adding `snapshots` and `snapshot_id` to content tables (Report 2). Webhook with signature verification and delivery de-duplication. Re-parse only files in the PR diff. Effective-view queries. Handle `synchronize`, `closed`, `merged`.
* **Done when:** two concurrent PRs on one repo see only their own changes, and closing one leaves Main untouched.

### Step 6 — One agent, end-to-end, before three agents (≈2 weeks)
* Build a **single Logic agent** with the retrieval tools and structured findings, and a plain "diff-only LLM" baseline. Do not build Security/Test agents or LangGraph orchestration until this works. A single tool-calling loop can be written without LangGraph; adopt it when you have branching/retry needs you can name.

### Step 7 — Hypothesis → test → sandbox, Python/pytest only (≈3 weeks)
* Docker with `--network none`, CPU/memory/time limits, read-only mount of the checkout, generated tests copied into a scratch dir. Baseline vs PR comparison with the outcome table from your spec. Keep JS/Java execution out of scope and say so.

### Step 8 — Evidence, report, GitHub comments (≈2 weeks)
* Findings/evidence tables (Report 2 §6), verification status separate from severity, dashboard detail view, PR comment.

### Step 9 — Evaluation & hardening (reserve real time for this)
* See §5. Then queues, caching, monitoring.

---

## 5. Challenges to settle now (they determine whether this is a strong project)

These are questions an examiner will ask; better to have answers early.

1. **Who is the user and what is their alternative?** Existing AI reviewers (e.g. CodeRabbit, GitHub Copilot review) already exist; "AI + RKB" alone is not the novelty. Your defensible claim is *execution-verified findings with baseline/PR comparison*. Build and lead with that.
2. **What is the baseline?** At minimum: (a) an LLM given only the diff, (b) the same LLM given diff + RKB context, (c) full PatchProof with verification. Without (a) and (b) you cannot show the RKB or the verification adds anything.
3. **How is success measured?** Candidate metrics: precision of reported findings, % of findings that are *verified*, reproduction rate on known bugs, false-positive rate on clean PRs, tokens per review, wall-clock per review.
4. **What dataset?** You need PRs/commits with known bugs. Candidates to investigate (confirm licenses and suitability yourselves): BugsInPy (Python), Defects4J (Java), SWE-bench-style instances. Plus injected-bug PRs on your own repositories. Avoid leakage: do not tune prompts on the same items you report results on, and be aware that public benchmarks may be in the LLM's training data.
5. **A failing generated test is not a bug.** Your spec says this already; the design consequence is that the *test itself* must be validated — e.g. require it to pass on the baseline for the unchanged behaviour, run it multiple times for flakiness, and keep "Inconclusive" as a first-class result.
6. **Scope discipline.** Four parsed languages is fine; verified execution for one (Python) is a realistic major-project scope. State it explicitly as a limitation, not as a gap.
7. **Security of running untrusted code.** Docker is isolation, not a perfect boundary: no host mounts except read-only code, no secrets in env, no network, resource limits, and consider gVisor/Firecracker as future work.

---

## 6. Suggested immediate next action

Do **Step 0 and Step 1** next; they unblock everything and are low-risk. I would not start agents or the sandbox until Step 3 (resolution) has measured numbers, because agent quality is bounded by the quality of the context the RKB can return.
