# PatchProof — Database Schema v2

Date: 2026-12-03 · Supersedes the proposal sections of `02_Database_Architecture.md`.
Status: **implemented on branch `feature/schema-v2` and tested against a scratch PostgreSQL 17. NOT applied to Supabase.** The live Supabase schema has not been compared (see §11).

## 0. Decisions and assumptions this design uses

| # | Decision | Source |
|---|---|---|
| 1 | Existing data is disposable → one clean v2 baseline migration, no data migration | you |
| 2 | Demo scale, no partitioning now; keys chosen so hash-partitioning by `repo_id` can be added later | you |
| 3 | Schema, parsing and resolution target Python, JS, TS, Java. *Assumption:* sandbox **execution** is a separate capability and may stay Python-only at first | you + my assumption, tell me if wrong |
| 4 | `repository_database_registry` is dropped | you |
| 5 | UUID primary keys stay | you |
| 6 | A `symbol_embeddings` table is created but unused for now | you |
| 7 | Knowledge base + snapshots get migrations; review-lifecycle tables stay a design (§6) | you |
| 8 | Output: this design doc first, then Alembic migrations and updated models | default |
| 9 | All reads go through FastAPI; authorization is enforced in the service layer, RLS is defence in depth | default |
| – | A scan with some failed files still becomes READY; failures are counted, not hidden | default |

**What stays from your current approach:** shared tables scoped by `repo_id`; composite FKs `(repo_id, x_id)` so cross-repo links are impossible; parser → mapper → persistence layering; `content_hash` incremental rescans; `parser_symbol_id`; `extra JSONB`; unresolved references stored, never dropped.

**What changes, in one list:**
1. New **`snapshots`** table; `files` belong to a snapshot (Main layer + small PR layers).
2. `repository_versions` + `scan_history` → **`snapshots`** + **`scans`** (one vocabulary, no contradicting CHECKs).
3. Call/import **resolution columns** with a confidence level; `relationships` keeps only derived edges.
4. Search + test-awareness columns and indexes; embeddings table.
5. DB-backed **`sessions`** (replaces the in-memory dict).
6. `repository_database_registry` and `is_deleted` removed (deleted files are removed from MAIN; PR layer uses `change_type='DELETED'`).

---

## 1. The whole schema in one picture

```mermaid
erDiagram
    users ||--o{ user_repositories : "joins"
    repositories ||--o{ user_repositories : "shared by"
    users ||--o{ sessions : "logs in"

    repositories ||--o{ snapshots : "has layers"
    snapshots ||--o{ scans : "indexed by"
    snapshots ||--o{ files : "contains"

    files ||--o{ symbols : "defines"
    symbols ||--o{ symbols : "parent of"
    symbols ||--o{ parameters : "has"
    symbols ||--o{ variables : "scopes"
    files ||--o{ variables : "declares"
    files ||--o{ imports : "has"
    files ||--o{ function_calls : "contains call"
    symbols ||--o{ function_calls : "makes"
    symbols ||--o{ function_calls : "is called (target)"
    symbols ||--o{ unresolved_references : "leaves"
    symbols ||--o{ relationships : "edge endpoint"
    files ||--o{ relationships : "edge endpoint"
    files ||--o{ imports : "is imported (target)"
    repositories ||--o{ symbol_embeddings : "by body_hash"
```

Everything below `repositories` carries `repo_id`, and every parent link is a **composite FK** `(repo_id, parent_id)`.
Layer membership is stored once, on `files.snapshot_id`; children inherit it through their file (no redundant `snapshot_id` on children — simpler, and fine at demo scale; denormalising it is the first optimisation if layer queries become slow).

---

## 2. Table reference

Notation: **PK**, **FK→** (composite where stated), **UQ** unique, **IX** index. All timestamps `timestamptz`. All `repo_id` FKs `ON DELETE CASCADE`, so deleting a repository removes everything beneath it, in both the SQL and the ORM (they must agree — currently they don't).

### A. Identity and access

**users** — `user_id` PK · `github_id` UQ · `github_username` · `email` · `avatar_url` · `last_login_at` · `created_at/updated_at`

**repositories** — `repo_id` PK · `github_repo_id` UQ · `repo_name` · `full_name` · `description` · `default_branch` · `visibility` · `clone_url` · `installation_id` (GitHub App) · `last_fetched_at` · `created_at/updated_at`

**user_repositories** — PK (`user_id`,`repo_id`) · `role` (`OWNER|MEMBER`) · `created_at`. Authorization source of truth: a user may read a repo iff a row exists.

**sessions** — `session_id` PK · `token_hash` UQ (store a hash, never the token) · `user_id` FK→users · `created_at` · `expires_at` · `last_seen_at`. IX (`user_id`), IX (`expires_at`). Replaces `user_sessions = {}` so logins survive restarts and multiple workers. Do **not** store GitHub access tokens here.

### B. Layers and indexing bookkeeping

**snapshots** — one *logical* repository state.

| column | notes |
|---|---|
| `snapshot_id` PK | |
| `repo_id` FK→repositories | |
| `kind` | `MAIN` \| `PR` |
| `commit_sha` char(40) | for MAIN: the commit currently indexed (updated only when a scan commits); for PR: head commit |
| `base_snapshot_id` | PR layer → the MAIN layer it overlays (NULL for MAIN) |
| `base_commit_sha` | PR's merge-base/base commit |
| `pr_number`, `head_sha` | identify a PR layer now; the later `pull_requests`/`pr_revisions` tables will reference `snapshot_id` (kept out so this migration has no dependency on later phases) |
| `status` | `BUILDING` \| `READY` \| `FAILED` \| `DISCARDED` |
| `created_at`, `ready_at` | |

* UQ (`repo_id`,`snapshot_id`) → composite FK target.
* UQ (`repo_id`) **WHERE `kind='MAIN'`** → exactly one MAIN layer per repo (created when the repo is first connected).
* UQ (`repo_id`,`pr_number`,`head_sha`) **WHERE `kind='PR'`** → re-delivered webhook can't build the same PR layer twice.
* CHECK: `kind='MAIN'` ⇒ `base_snapshot_id IS NULL`; `kind='PR'` ⇒ `base_snapshot_id IS NOT NULL AND pr_number IS NOT NULL`.
* FK (`repo_id`,`base_snapshot_id`) → snapshots(`repo_id`,`snapshot_id`) — a PR can only overlay a layer of its own repo.

**MAIN is mutated in place, atomically.** A scan runs in one transaction (your current `parse_stage` already commits once at the end), so readers see the old state until commit (Postgres MVCC), and a failed scan rolls back to the last good state. That is what replaces "only a completed version can be active": the MAIN snapshot's `status` is `READY` only after a successful commit, and a failed *rescan* leaves the previous data intact with a FAILED row in `scans`.

**scans** (replaces `scan_history`) — one row per indexing attempt, for history/debugging.
`scan_id` PK · `repo_id` · `snapshot_id` (composite FK) · `scan_type` (`FULL|INCREMENTAL|PR_OVERLAY`) · `from_commit_sha` · `to_commit_sha` · `status` (`QUEUED|RUNNING|COMPLETED|COMPLETED_WITH_ERRORS|FAILED|CANCELLED`) · counters `files_added/updated/unchanged/deleted/failed` · `symbols_count` · `calls_resolved/unresolved` (filled by the resolver) · `error_message` · `started_at/completed_at`.
UQ (`snapshot_id`) **WHERE `status='RUNNING'`** → never two concurrent scans on one layer. IX (`repo_id`,`started_at` DESC).

**Single source of status words:** define each vocabulary once as a Python `Enum` and mirror it in the CHECK. Today the code and the constraints disagree; this is the fix.

### C. Code facts (written by the parser, never by AI)

**files**
`file_id` PK · `repo_id` · `snapshot_id` · `file_path` · `old_path` (renames) · `change_type` (`BASE` for MAIN rows; `ADDED|MODIFIED|DELETED|RENAMED` in a PR layer) · `file_name` · `extension` · `language` · `content_hash` · `git_blob_sha` · `size_bytes` · `line_count` · `is_test` · `parse_status` (`PARSED|FAILED|UNSUPPORTED|SKIPPED`) · `parse_error` · `module_name` · `package_name` · `extra JSONB` · `created_at/updated_at`.
* UQ (`repo_id`,`snapshot_id`,`file_path`) — same path may exist once per layer.
* UQ (`repo_id`,`file_id`) — composite FK target for every child.
* FK (`repo_id`,`snapshot_id`) → snapshots, `ON DELETE CASCADE` — discarding a PR layer deletes its whole subtree.
* IX (`repo_id`,`snapshot_id`,`language`); IX (`repo_id`,`snapshot_id`) **WHERE `is_test`**; trigram GIN on `file_path`.
* Hard-delete removed files from MAIN (no `is_deleted` tombstones); the PR layer records deletions as `change_type='DELETED'` with no children.

**symbols**
`symbol_id` PK · `repo_id` · `file_id` · `parent_symbol_id` · `parser_symbol_id` · `symbol_name` · `qualified_name` · `symbol_type` · `signature` · `return_type` · `start_line` · `end_line` · `decorated_start_line` · `visibility` · `is_public` · `is_test` · `docstring` · `body_hash` · `complexity` · `search_vector tsvector` (generated from name+signature+docstring) · `extra JSONB`.
* FK (`repo_id`,`file_id`) → files; FK (`repo_id`,`parent_symbol_id`) → symbols (self); both CASCADE. UQ (`repo_id`,`symbol_id`).
* UQ (`file_id`,`parser_symbol_id`) **WHERE `parser_symbol_id IS NOT NULL`** — changed from today's repo-wide unique, which would collide as soon as MAIN and a PR layer both contain the same symbol. The persistence code's `symbol_id_map` must become **per snapshot**.
* IX (`repo_id`,`file_id`); (`repo_id`,`parent_symbol_id`); (`repo_id`,`qualified_name`); (`repo_id`,`body_hash`); trigram GIN on `symbol_name` and `qualified_name`; GIN on `search_vector`.

**parameters** — unchanged shape: `parameter_id`, `repo_id`, `symbol_id`, `parameter_name`, `parameter_type`, `default_value`, `position`, `parameter_kind`, `extra`. FK (`repo_id`,`symbol_id`) CASCADE. IX (`repo_id`,`symbol_id`).

**variables** — unchanged shape. FKs to files and (nullable) symbols, CASCADE. IX (`repo_id`,`file_id`), (`repo_id`,`symbol_id`).

**imports** — current columns plus resolution:
`import_id` · `repo_id` · `file_id` · `module_name` · `imported_name` · `alias` · `line_number` · **`target_file_id`** (nullable, FK composite → files, `ON DELETE SET NULL (target_file_id)`) · **`target_symbol_id`** (nullable; for `from x import y`) · **`resolution`** (`PENDING|EXACT|INFERRED|AMBIGUOUS|EXTERNAL|UNRESOLVED`) · `resolution_method` · `extra`.
IX (`repo_id`,`file_id`); (`repo_id`,`target_file_id`) → "who imports this file?".
Resolution lives **on the fact row** instead of being duplicated into `relationships`; file-level dependencies are a view (§4).

### D. The graph

**function_calls** — call-site facts + their resolution:
`call_id` · `repo_id` · `source_file_id` · `source_symbol_id` (NULL = module-level call) · `called_name` · `receiver` (promoted from `extra`; the resolver needs it) · `call_kind` · `arguments JSONB` · `line_number` · **`target_symbol_id`** · **`resolution`** (`PENDING|EXACT|INFERRED|AMBIGUOUS|EXTERNAL|UNRESOLVED`) · `resolution_method` (`same_file|import|self_method|unique_name|…`) · `candidate_count` · `extra`.
* `target_symbol_id` FK composite → symbols, `ON DELETE SET NULL (target_symbol_id)` (PostgreSQL 15+ column-list form; needed because a plain `SET NULL` would also null `repo_id`). Safety net only — the persistence code still marks affected rows `PENDING` explicitly when it clears a file, as it nulls them today.
* IX (`repo_id`,`target_symbol_id`) → callers; (`repo_id`,`source_symbol_id`) → callees; (`repo_id`,`source_file_id`); (`repo_id`,`called_name`) → resolver lookups; partial IX (`repo_id`) **WHERE `resolution='PENDING'`** → incremental resolution work-queue.
* Confidence meaning: `EXACT` = proven by scope/import; `INFERRED` = single plausible target (e.g. unique method name); `AMBIGUOUS` = several candidates, none linked; `EXTERNAL` = third-party/stdlib (not counted as "unresolved", kept for security-sink detection); `UNRESOLVED` = could not tell.

**relationships** — **derived symbol/file edges only** (calls and imports already have their own tables):
`relationship_id` · `repo_id` · `source_file_id`/`target_file_id` **or** `source_symbol_id`/`target_symbol_id` (your existing either-or CHECK stays) · `relationship_type` (`INHERITS|IMPLEMENTS|OVERRIDES|TESTS|REFERENCES|EXPORTS`) · `resolution` · `resolution_method` · `line_number`.
UQ over (`repo_id`, endpoints, `relationship_type`) → re-running the resolver is idempotent. IX on each endpoint + type.

**unresolved_references** — kept: free names the parser could not classify. `reference_id`, `repo_id`, `source_symbol_id`, `reference_name`, `reference_type`, `line_number`, `resolution_status` (`UNRESOLVED|AMBIGUOUS|EXTERNAL|RESOLVED`). IX (`repo_id`,`source_symbol_id`).

### E. Search and semantic retrieval

* Extensions: `pg_trgm` (now), `vector` (only when you use embeddings).
* **symbol_embeddings** — created now, unused: `repo_id` · `body_hash` · `model` · `embedding vector(N)` · `created_at`, PK (`repo_id`,`body_hash`,`model`). Keyed by hash, not `symbol_id`, so an unchanged function keeps its vector across rescans and across MAIN/PR layers. `N` is a placeholder until you choose an embedding model; changing it means recreating the column — cheap, since the table is empty. The vector index is created later.

---

## 3. How the PR overlay works

* **MAIN layer:** every file of the trusted default-branch state.
* **PR layer:** *only* files the PR touches (`ADDED|MODIFIED|DELETED|RENAMED`) + their symbols/calls/imports.
* **Effective files for PR layer `P` over MAIN `M`:**

```sql
SELECT * FROM files WHERE snapshot_id = :P AND change_type <> 'DELETED'
UNION ALL
SELECT m.* FROM files m
WHERE m.snapshot_id = :M
  AND NOT EXISTS (SELECT 1 FROM files p
                  WHERE p.snapshot_id = :P AND p.repo_id = m.repo_id
                    AND (p.file_path = m.file_path OR p.old_path = m.file_path));
```

Wrapped as SQL function `effective_files(repo_id, snapshot_id)`; every retrieval query joins through it.

**Worked example — the `applyDiscount` case from your spec.** The PR modifies `pricing.py`.
1. PR layer holds a new `pricing.py` row and new symbol/call rows (new ids).
2. `calculatePrice` lives in unchanged `cart.py` → read from MAIN. Its call row points at the **MAIN** `applyDiscount` symbol (the old version).
3. "Callers of `applyDiscount` in the PR state": take MAIN call rows whose target symbol sits in a file the PR replaced, map that target to the PR layer by **`(file_path, qualified_name)`**, keep callers whose own file is still effective, and union with PR-layer calls to the new symbol.
4. If step 3's mapping finds **no** matching symbol (function renamed/deleted by the PR), the MAIN caller is a **broken reference** — a deterministic, high-value signal handed to the agents (view `broken_references`).

Merge: re-index the changed files from the real target-branch commit into MAIN (the incremental persistence you already wrote), then `DELETE` the PR snapshot (cascades). Closed unmerged: delete it. MAIN rows never point into a PR layer, so a PR layer can always be deleted safely.

---

## 4. Views and functions (no storage cost)

| Name | Purpose |
|---|---|
| `effective_files(repo, snapshot)` | the proposed repository state (§3) |
| `effective_symbols(repo, snapshot)` | symbols of effective files |
| `symbol_edges` | `function_calls` (linked) ∪ symbol-level `relationships`, normalised to `(repo_id, src_symbol, dst_symbol, kind, resolution)` |
| `file_dependencies` | file→file edges from `imports.target_file_id` |
| `broken_references(repo, snapshot)` | effective calls/imports whose target vanished in the PR layer |
| `unresolved_rate(repo, snapshot)` | quality metric for reports |

---

## 5. How each agent tool is served

| Tool | Query shape | Index used |
|---|---|---|
| `get_symbol` | `symbols` by (`repo_id`,`qualified_name`) via `effective_files` | `symbols (repo_id, qualified_name)` |
| `get_function_content` | symbol's `file_path` + `start_line..end_line` → `git show <commit>:<path>`; **no code stored in DB** | – |
| `get_callers` / `get_callees` | `function_calls` by target / source symbol (+ §3 mapping for PR) | `(repo_id,target_symbol_id)` / `(repo_id,source_symbol_id)` |
| `get_file_dependencies` | `imports` by file / `target_file_id` | `(repo_id,file_id)`, `(repo_id,target_file_id)` |
| `get_related_tests` | `relationships` `TESTS` edges + `files.is_test` | endpoint + type indexes |
| `search_repository` | trigram on names/paths; full-text on `search_vector` | GIN indexes |
| impact analysis | depth-limited, cycle-safe recursive CTE over `symbol_edges` | call/relationship indexes |
| uncertainty | `resolution` / `candidate_count` returned with every edge | – |

---

## 6. Review lifecycle (design only — not in the first migrations)

```mermaid
erDiagram
    repositories ||--o{ pull_requests : has
    pull_requests ||--o{ pr_revisions : "one per head commit"
    pr_revisions ||--o| snapshots : "overlay layer"
    pr_revisions ||--o{ review_runs : "reviewed by"
    review_runs ||--o{ findings : produces
    findings ||--o{ hypotheses : "tested as"
    hypotheses ||--o{ verification_runs : "executed in"
    verification_runs ||--o{ evidence_artifacts : captures
    findings ||--o{ finding_feedback : "gets"
    repositories ||--o{ webhook_deliveries : receives
```

* `pull_requests`: `repo_id`, `github_pr_number`, `title`, `state`, `base_branch`, `author`; UQ (`repo_id`,`github_pr_number`).
* `pr_revisions`: `pr_id`, `base_sha`, `head_sha`, `snapshot_id`, `is_current`; a new push adds a row and marks older reviews `STALE`.
* `webhook_deliveries`: `delivery_id` UQ (GitHub's delivery id) — duplicate events are no-ops.
* `review_runs`: model, prompt version, token budget/used, status, timings.
* `findings`: `category`, **`severity`** and **`verification_status`** as separate columns, `file_path` + `symbol_qualified_name` (**not** `symbol_id`, because PR-layer ids die with the layer), lines, description, expected/observed behaviour, `introduced_by_pr`, `dedup_key`.
* `hypotheses`, `verification_runs` (target `BASELINE|PR`, commit, image digest, exit code, outcome, `env_error`), `evidence_artifacts` (kind, `storage_ref`, `sha256`; logs live in object storage, not rows), `finding_feedback` (`ACCEPTED|REJECTED|FALSE_POSITIVE`).

---

## 7. Does this schema solve the problems? (honest check)

| # | Problem found earlier | Solved? | How / what remains |
|---|---|---|---|
| 1 | Status words contradict CHECKs | **Yes** | One vocabulary per table, mirrored as Python Enum + CHECK; scan success tracked in `scans`, liveness in `snapshots.status`. Needs the code updated to match. |
| 2 | Call graph never populated | **Schema yes, data no** | `resolution`, `target_*` columns, work-queue index and `symbol_edges` exist. The **resolver code is still unwritten** and its accuracy is unproven. |
| 3 | No confidence on links | **Yes** | `resolution` + `resolution_method` + `candidate_count`. |
| 4 | Schema not reproducible / four tables undocumented | **Yes, once migrated** | One Alembic baseline creates all tables; SQL file becomes obsolete. |
| 5 | ORM vs SQL disagree on `ON DELETE` | **Yes** | One rule (cascade from `repo_id`), set in the models and migration. Add a "delete a repo with data" test. |
| 6 | Registry table contradicts design | **Yes** | Dropped. |
| 7 | No place for PR overlay | **Yes** | `snapshots` + `files.snapshot_id` + `effective_files`. Cross-layer edge mapping (§3) is query logic that must be tested, not a DB guarantee. |
| 8 | Same-path/same-symbol collisions across layers | **Yes** | Uniques re-scoped to (`repo_id`,`snapshot_id`,`file_path`) and (`file_id`,`parser_symbol_id`). |
| 9 | No search / test awareness | **Yes** | `is_test`, `TESTS` edges, trigram + full-text indexes. |
| 10 | Missing FK indexes (rescans/lookups scan) | **Yes** | Every composite FK has a leading-`repo_id` index; verify with `EXPLAIN` after migration. |
| 11 | No store for reviews/evidence | **Design only** | §6 sketched; created in Phases 4–8. |
| 12 | Sessions in memory | **Yes** | `sessions` table. (Login code must be changed.) |
| 13 | Scale | **Adequate for demo** | Leading-`repo_id` indexes mean lookups don't scan all repos. No partitioning by choice; UUID PKs and composite keys keep it addable. Unmeasured — benchmark before claiming numbers. |
| 14 | Shared-DB authorization | **Partly** | `user_repositories` is the source of truth; actual enforcement is in the service layer. RLS is *not* designed in detail yet and must be tested. |

### What this schema does **not** solve (don't claim otherwise)

1. **Resolution accuracy.** Tree-sitter is syntactic. Dynamic receivers (`obj.method()`) stay `AMBIGUOUS`/`UNRESOLVED`. The schema records the uncertainty; it cannot remove it. Measure per language on hand-labelled call sites.
2. **Layer consistency is not fully DB-enforced.** A composite FK keeps edges inside one repo, but nothing stops a bug from linking a PR-layer symbol to a symbol of a *different* PR's layer. Mitigation: the resolver only targets `effective_*` layers, plus a test and a periodic consistency query.
3. **Rename detection** relies on git's similarity detection (`old_path`); heuristic renames can be missed, which shows up as delete + add.
4. **MAIN rescans take row locks/time** while a PR layer is being read; fine for a demo, a concurrency test is needed.
5. **`SET NULL (col)` needs PostgreSQL ≥ 15.** Check the Supabase version; if older, drop the safety net and rely on code.
6. **Not verified against your live DB** — the existing indexes, installed CHECKs and RLS state are unknown until you run the five queries.
7. **Executing generated tests in all four languages** is not a schema matter and is not decided here.

---

## 8. Code changes this schema implies

* `repository_persistence.py`: `symbol_id_map` scoped to the snapshot; stop writing `is_deleted`, delete rows instead; mark cleared inbound calls `PENDING` (it already nulls their targets); load `existing` files by (`repo_id`,`snapshot_id`).
* `row_mapper.py`: add `snapshot_id`-aware file rows; promote `receiver`, `call_kind`, `body_hash`, `complexity`, `decorated_start_line`, `is_test` out of `extra`.
* `parse_stage.py`: write `scans` + `snapshots` instead of `repository_versions`/`scan_history`; use the new status vocabulary; record counters.
* New: resolver service (per language, idempotent, driven by the `PENDING` work-queue) and a `RepoContext` retrieval service.

## 9. Migrations (as implemented)

Because data is disposable there is one clean baseline. Files are in `backend/migrations/versions/`.

| Revision | Content |
|---|---|
| `0001_v2_baseline` | PostgreSQL >= 15 guard; `pgcrypto` + `pg_trgm`; **drops the v1 tables**; creates all tables, constraints and indexes (generated from the models, so models and database cannot drift) |
| `0002_effective_views` | `effective_files()`, `effective_symbols()`, `symbol_edges`, `file_dependencies`, `broken_call_references()` |
| `0003_symbol_embeddings` | `vector` extension + `symbol_embeddings`; **skips itself** if pgvector is not available |

The old two revisions were deleted (they only added columns to hand-made tables and could not run on an empty database). Consequence for a database that already has them: Alembic refuses with "Can't locate revision" until its version table is reset. Verified procedure (simulated on a v1-shaped scratch database):

```bash
alembic stamp --purge base     # forget the old revision id
alembic upgrade head           # drops v1 tables, creates v2
alembic check                  # must print: No new upgrade operations detected.
```

## 10. How to prove the schema works

1. **Isolation test:** two repos with identical paths/symbols — no query path returns cross-repo rows.
2. **Idempotent rescan:** unchanged repo → zero rows written.
3. **Overlay equivalence:** `effective_*` for a PR layer = a full fresh scan of the PR head (diff symbol and edge sets), including a rename, a deletion and two overlapping PRs.
4. **Delete test:** deleting a PR layer leaves MAIN byte-identical; deleting a repo leaves zero orphan rows.
5. **`EXPLAIN` check:** callers, search and depth-3 impact queries use index scans; record timings.

## 11. Implementation status and test evidence

Implemented on `feature/schema-v2` (not merged, not applied to Supabase):

* Models, `database/enums.py` (one vocabulary for the Python code and the CHECK constraints), 3 migrations.
* `row_mapper.py` (promoted columns, `snapshot_id`, `is_test`), `repository_persistence.py` (snapshot-scoped, hard deletes, inbound links marked `PENDING`), `parse_stage.py` (`scans` + `snapshots`, atomic scan, stale-scan reclaim), new `test_detection.py`. Dead `repository_pipeline.py` removed.
* Tests: 6 existing unit tests still pass; 24 new integration tests (`backend/tests/integration/`) run against a real PostgreSQL and cover repo isolation via composite FKs, constraint enforcement, idempotent rescans, cascade deletes, the PR overlay functions, `broken_call_references`, search indexes and the scan lifecycle (including failed rescan keeping the previous state). A deliberate bug in the "mark inbound links PENDING" logic was caught by the intended test.
* Measured on the scratch database (one machine, small repos — indicative only, not a benchmark): 18 files in 4 languages -> 453 symbols and 2,147 call sites persisted in 0.5 s; an unchanged rescan wrote 0 rows. CityMatch (30 JS files) persisted in 0.1 s.

**Not done / not verified:**

* Not applied to Supabase; not compared against the live schema (installed CHECKs, RLS, Postgres version, whether pgvector exists there).
* The resolver does not exist yet: every call and import stays `PENDING`. The overlay functions are tested with hand-set links, not with real resolver output.
* The PR layer is built by test helpers only; the real PR-overlay builder, webhook handling and rename detection are Step 5.
* `routes/repositories.py` (clone), login and sessions still use the old behaviour; they do not write `users`/`repositories`/`snapshots` or start scans yet (roadmap Step 1).
* Not tested with the `psycopg2` driver (tests ran on psycopg 3).
* `unsupported` files (known language, no extractor) are still not stored.
* One of 30 CityMatch files (`frontend/src/components/InfoForm.jsx`, near line 383) fails to parse in the JS extractor; its cause was not investigated.

## 12. Applied to Supabase (2026-12-03)

- Server: PostgreSQL 17.11; `pgcrypto`, `pg_trgm`, `vector` available and installed by the migrations.
- Ran `alembic stamp --purge base` then `alembic upgrade head` (0001 to 0004). The v1 tables were dropped
  (they held 1 repository, 29 files, 46 symbols, 376 calls, 82 imports of re-scannable test data).
- Live state: 15 tables + `alembic_version`, 25 foreign keys, 14 CHECK constraints, 2 views, 3 functions,
  RLS enabled on all 15 tables, `anon`/`authenticated` privileges revoked, views `security_invoker`.
  The backend connects as `postgres`, which bypasses RLS. `alembic check` reports no drift.
- Migration `0004` was added for the lockdown (Supabase exposes `public` through its REST API).
- CityMatch scanned through `run_scan_job` (FULL then INCREMENTAL): 30 files, 46 symbols, 196 variables,
  82 imports, 376 calls; the rescan wrote 0 rows. Counts equal the v1 data. All 376 calls are `PENDING`
  (no resolver yet).
- Known gap: `InfoForm.jsx` is stored as `FAILED` because tree-sitter-javascript 0.25.0 rejects a bare `&` in
  JSX text (`<Label>Distance & Travel</Label>`). The extractor still recovers 2 symbols, 2 imports and 60
  calls from it, but persistence discards files that carry a `parse_error`. Proposed fix: a `PARTIAL`
  parse status.
- Full-text search over camelCase identifiers does not match word parts (`search` does not match
  `searchPlaces`); use the trigram or `ILIKE` path for partial names.

### 12.1 Export aliases (added after the ShapesDemo test)

- Parser: `FileInfo.export_targets` maps each exported name to the local name it refers to
  (`{"helper": "internalHelper", "default": "Shape"}`); JS/TS only (TS also records `export =`).
  Re-exports (`export { x } from "./m"`) have no local target and are left out.
- Stored in `files.extra.export_targets`, and as `symbols.extra.exported_as` (list) on top-level symbols,
  so an importer can be followed to its definition from either side.
- Limitation found: an unchanged file is skipped on rescan (content hash), so a parser improvement does not
  backfill rows already stored. Needs a parser-version marker on files (not built).
- Not covered yet: alias chains through `export * from`, Python `__all__` aliases, Java.
