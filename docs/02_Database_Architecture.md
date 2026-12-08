# PatchProof — Database Architecture for the Repository Knowledge Base

> **Superseded for the proposed design by [03_Database_Schema_v2.md](03_Database_Schema_v2.md)** (final table list, relationships and problem check). Sections 1–2 here (current schema) are still accurate.

Date: 2026-12-02 · Target: PostgreSQL (Supabase) · Audience: you, when writing migrations and the retrieval service.

Sections 1–2 describe what exists **[verified from models/SQL]**. Sections 3–8 are **proposed** and do not exist yet.

---

## 1. Current schema (as implemented)

```mermaid
erDiagram
    users ||--o{ user_repositories : has
    repositories ||--o{ user_repositories : shared_by
    repositories ||--o{ files : contains
    repositories ||--o{ repository_versions : indexed_as
    repositories ||--o{ scan_history : scanned
    files ||--o{ symbols : defines
    symbols ||--o{ symbols : parent_of
    symbols ||--o{ parameters : has
    symbols ||--o{ variables : scopes
    files ||--o{ imports : has
    symbols ||--o{ function_calls : makes
    symbols ||--o{ unresolved_references : leaves
    files ||--o{ relationships : file_edge
    symbols ||--o{ relationships : symbol_edge
    repository_versions ||--o{ scan_history : produced
```

| Table | Role | Key constraints |
|---|---|---|
| `users`, `repositories`, `user_repositories` | identity + sharing | `github_id`, `github_repo_id` unique |
| `files` | one row per source file | `UNIQUE(repo_id, file_path)`, `UNIQUE(repo_id, file_id)` (FK target), soft delete `is_deleted`, `content_hash` |
| `symbols` | functions/classes/methods | composite FK to `files(repo_id,file_id)`; self-FK `parent_symbol_id` same repo; `UNIQUE(repo_id, parser_symbol_id)` partial |
| `imports`, `parameters`, `variables`, `function_calls` | parser facts | all composite-FK'd by `repo_id` |
| `relationships` | intended graph edges | CHECK: either (file→file) or (symbol→symbol); **currently never written** |
| `unresolved_references` | names the parser could not classify | |
| `repository_versions`, `scan_history` | indexing bookkeeping | one active version per repo (partial unique index) |
| `repository_database_registry` | vestigial (database-per-repo idea) | recommend removing |

**What the schema already gets right:** repository isolation is enforced by composite foreign keys, not by hoping every query includes `WHERE repo_id = …`. Keep this pattern for every new table.

**What it cannot yet do:**

1. Represent anything but "one current state" — no commit/PR dimension (needed for PR-RKB and for avoiding stale reads).
2. Serve callers/callees — call sites are stored but not linked to targets, and there is no confidence on links.
3. Serve source text, search, or semantic retrieval efficiently.
4. Hold anything after the RKB: PRs, reviews, findings, evidence, feedback.

---

## 2. Design goals (what "efficient for AI agents" means concretely)

Agents ask a small set of questions, repeatedly. The schema should make each one a **single indexed query**:

| Agent tool | Needs |
|---|---|
| `get_symbol(name or qualified_name)` | index on `(repo_id, snapshot, qualified_name)` |
| `get_function_content` | line range + commit → read from git, no DB blob |
| `get_callers / get_callees(symbol, depth)` | resolved edges indexed on both ends, with confidence |
| `get_file_dependencies` | import edges file→file |
| `get_related_tests(symbol)` | `TESTS` edges + `files.is_test` |
| `search_repository(text)` | trigram on names, full-text on docstrings/signatures, later vector |
| `get_historical_findings(symbol)` | findings indexed by symbol qualified name + file path (not by volatile ids) |
| impact analysis for a PR | changed symbols → recursive reverse traversal, depth-limited |

Principles: facts are deterministic and rebuilt from parsing; **edges carry confidence**; nothing is stored that can be recomputed cheaply from git; every table is repo-scoped by composite FK.

---

## 3. Proposed: snapshots (Main RKB + PR overlay in one set of tables)

**Problem:** your spec wants a trusted Main RKB plus a temporary PR-RKB that overlays it, without copying the whole repo per PR.

**Design — layered snapshots**

```
snapshots
  snapshot_id   UUID PK
  repo_id       UUID  FK repositories
  kind          'MAIN' | 'PR'
  commit_sha    char(40)          -- the exact state this layer describes
  base_snapshot_id UUID NULL      -- PR layer points at the MAIN layer it overlays
  base_commit_sha  char(40) NULL  -- PR base
  pr_id         UUID NULL FK pull_requests
  status        'BUILDING' | 'READY' | 'FAILED' | 'DISCARDED'
  created_at, completed_at
  UNIQUE (repo_id, snapshot_id)               -- composite FK target
  UNIQUE (repo_id) WHERE kind='MAIN' AND status='READY'   -- one live MAIN per repo
  UNIQUE (repo_id, pr_id, commit_sha) WHERE kind='PR'     -- idempotent per head commit
```

Add `snapshot_id` to `files` (and carry it down). Change uniqueness to `UNIQUE(repo_id, snapshot_id, file_path)`. Child tables (`symbols`, `imports`, `function_calls`, `parameters`, `variables`, `relationships`, `unresolved_references`) hang off `files`/`symbols` via composite FKs as today, so they inherit the snapshot through their file and **need no snapshot column** — less migration, less redundancy.

**What a PR snapshot stores:** only files touched by the PR, with `change_type` (`ADDED|MODIFIED|DELETED|RENAMED`) and `old_path` for renames. Deleted files are a row with `change_type='DELETED'` and no children. Everything else is read from MAIN.

**Effective view** (what agents see): for snapshot `P` over base `M`:

```sql
-- files visible in the proposed state
SELECT f.* FROM files f
WHERE f.snapshot_id = :P AND f.change_type <> 'DELETED'
UNION ALL
SELECT f.* FROM files f
WHERE f.snapshot_id = :M
  AND NOT EXISTS (SELECT 1 FROM files p
                  WHERE p.snapshot_id = :P AND p.repo_id = f.repo_id
                    AND (p.file_path = f.file_path OR p.old_path = f.file_path));
```

Wrap as an SQL function `effective_files(snapshot_id)` or have the service layer compose it. Symbols/edges for the effective state are the union of children of the effective files.

**The one real subtlety — cross-layer edges.** If a PR edits `applyDiscount`, MAIN's `calculatePrice → applyDiscount` edge points at a MAIN symbol that is *replaced* in the PR. Resolve by **qualified name, not row id**, at query time: the overlay lookup maps an edge's target `(file_path, qualified_name)` to whichever layer currently owns that file. Practical approach: when building a PR snapshot, (a) re-resolve calls *inside changed files* against the effective view, and (b) for callers in *unchanged* files, find them by querying MAIN edges whose target lives in a changed file and match by `qualified_name` into the PR layer. Test this with a rename and a signature change; it is the part most likely to be wrong.

**Merge:** on merge, re-index the changed files from the real target-branch commit into the MAIN snapshot (the existing incremental persistence already does this), set MAIN `commit_sha`, then mark the PR snapshot `DISCARDED` and delete its rows (or keep a lightweight archive). MAIN never advances because a PR was merely tested.

**Why not alternatives?**
* *Copy the whole RKB per PR:* simple, but O(repo) per PR in rows and time; ruled out by your own requirement.
* *Snapshot-per-commit for everything (full history):* clean, but storage grows with every commit; only worth it if you need time-travel queries, which you don't yet.
* *Separate `pr_*` tables:* duplicates every table definition and every query; layered snapshots reuse them.

---

## 4. Proposed: resolved graph

Keep `function_calls` (raw call-site facts) and add resolution columns; use `relationships` for everything that is not a call.

```
function_calls   (+)
  resolution       'EXACT' | 'INFERRED' | 'AMBIGUOUS' | 'UNRESOLVED' | 'EXTERNAL'
  resolution_method text        -- 'same_file' | 'import' | 'unique_name' | 'self_method' ...
  candidate_count  int          -- for AMBIGUOUS
  target_symbol_id uuid NULL    -- already exists; only set for EXACT/INFERRED
  INDEX (repo_id, target_symbol_id)   -- callers
  INDEX (repo_id, source_symbol_id)   -- callees

relationships    (+)
  relationship_type  'IMPORTS' | 'INHERITS' | 'IMPLEMENTS' | 'TESTS' | 'REFERENCES' | 'EXPORTS'
  resolution, resolution_method, line_number
  UNIQUE (repo_id, source_*, target_*, relationship_type)   -- idempotent re-resolution
```

`EXTERNAL` matters: `requests.get()` is not "unresolved", it is a third-party call — keep it out of your unresolved-rate metric, but keep it for the Security agent (dangerous sink detection: `eval`, `subprocess`, SQL execution).

Add a **view** `symbol_edges` = calls ∪ symbol-level relationships, normalised to `(repo_id, src_symbol, dst_symbol, kind, resolution)`. Retrieval and impact analysis read only this view.

**Impact analysis** is a bounded reverse traversal:

```sql
WITH RECURSIVE impacted(symbol_id, depth, path) AS (
  SELECT :changed, 0, ARRAY[:changed]
  UNION ALL
  SELECT e.src_symbol, i.depth+1, i.path || e.src_symbol
  FROM impacted i
  JOIN symbol_edges e ON e.repo_id = :repo AND e.dst_symbol = i.symbol_id
  WHERE i.depth < :max_depth AND NOT e.src_symbol = ANY(i.path)   -- cycle guard
     AND e.resolution IN ('EXACT','INFERRED')                      -- optional: include AMBIGUOUS separately
)
SELECT DISTINCT symbol_id, min(depth) FROM impacted GROUP BY symbol_id;
```

Return ambiguous edges as a *separate* "possibly affected" list so agents can weigh them. A materialised closure table is premature; revisit only if measured latency demands it.

---

## 5. Proposed: columns/tables that make agent retrieval cheap

**files** (+): `is_test bool`, `git_blob_sha`, `change_type`, `old_path`, `line_count`, `summary text NULL` (Phase 4+ LLM file summary), `summary_hash` (invalidate when `content_hash` changes).

**symbols** (+): `is_public bool`, `is_test bool`, `body_hash` (already in `extra` — promote to a column; it keys embeddings and detects "symbol changed" vs "file changed"), `loc`. Keep `qualified_name`.

**Source text:** do **not** store bodies. Fetch via `git show <commit_sha>:<file_path>` and slice `start_line..end_line` (or `decorated_start_line`). Benefits: no duplication between MAIN and PR layers, always consistent with the commit, no large TOAST rows. Maintain a bare/cached clone (your Phase 8 caching) and an LRU for hot files.

**Search indexes:**

```sql
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE INDEX symbols_name_trgm ON symbols USING gin (symbol_name gin_trgm_ops);
CREATE INDEX symbols_qname_trgm ON symbols USING gin (qualified_name gin_trgm_ops);
CREATE INDEX symbols_repo_qname ON symbols (repo_id, qualified_name);
-- full-text over docstring + signature (add a generated tsvector column + GIN)
CREATE INDEX files_repo_path_trgm ON files USING gin (file_path gin_trgm_ops);
```

**Semantic retrieval (later, optional):** a separate table so it can be dropped/rebuilt without touching the RKB.

```
symbol_embeddings
  repo_id, body_hash, model, dim, embedding vector(dim)   -- pgvector, supported on Supabase
  PRIMARY KEY (repo_id, body_hash, model)
```

Keyed by `body_hash`, not `symbol_id`: unchanged functions keep their embedding across rescans and across MAIN/PR layers; you embed only new bodies. Use it to complement structural retrieval, as your spec says.

**Foreign-key indexes:** Postgres does **not** auto-index referencing columns. Confirm each composite FK has a matching index on `(repo_id, <fk col>)` — the SQL file indexes several but `imports`, `function_calls`, `parameters`, `variables` need checking. Missing ones make per-file deletes during rescans (`_clear_file_children`) sequential scans.

---

## 6. Proposed: review lifecycle tables (Phases 3–8)

Create these only when you reach each phase; shapes shown so the RKB design doesn't block them.

```mermaid
erDiagram
    repositories ||--o{ pull_requests : has
    pull_requests ||--o{ pr_revisions : head_commits
    pr_revisions ||--o| snapshots : overlay
    pr_revisions ||--o{ review_runs : reviewed_by
    review_runs ||--o{ findings : produces
    findings ||--o{ hypotheses : tested_as
    hypotheses ||--o{ verification_runs : executed
    verification_runs ||--o{ evidence_artifacts : captures
    findings ||--o{ finding_feedback : receives
```

| Table | Key columns |
|---|---|
| `pull_requests` | `repo_id`, `github_pr_number`, `title`, `state OPEN/CLOSED/MERGED`, `base_branch`, `author`; `UNIQUE(repo_id, github_pr_number)` |
| `pr_revisions` | `pr_id`, `base_sha`, `head_sha`, `snapshot_id`, `is_current`; new push = new row, old reviews marked `STALE` |
| `webhook_deliveries` | `delivery_id UNIQUE` (GitHub's `X-GitHub-Delivery`) for duplicate-event handling |
| `review_runs` | `revision_id`, `status`, `model`, `prompt_version`, `token_budget/used`, timings |
| `findings` | `run_id`, `category`, **`severity`**, **`verification_status`** (separate columns, per your principle), `file_path`, `symbol_qualified_name`, `start_line`, `title`, `description`, `expected_behavior`, `observed_behavior`, `confidence`, `introduced_by_pr bool NULL`, `dedup_key` |
| `hypotheses` | `finding_id`, `statement`, `preconditions`, `expected`, `predicted`, `generated_test_path/hash`, `test_validity` |
| `verification_runs` | `hypothesis_id`, `target ('BASELINE'|'PR')`, `commit_sha`, `image_digest`, `exit_code`, `duration_ms`, `outcome`, `env_error bool`, `resource_limits` |
| `evidence_artifacts` | `run_id`, `kind (STDOUT|STDERR|JUNIT|TRACE|COVERAGE)`, `storage_ref` (Supabase Storage / object store), `sha256`, `size` — large logs outside the table |
| `finding_feedback` | `finding_id`, `user_id`, `decision ACCEPTED|REJECTED|FALSE_POSITIVE`, `note` |

Notes:
* Findings reference code by **`file_path` + `qualified_name`**, not by `symbol_id`, because symbol ids live in a layer that is discarded when a PR closes. Persistent findings must survive that.
* `verification_status` ∈ `VERIFIED | NOT_REPRODUCED | UNVERIFIED | INCONCLUSIVE`; derive the baseline/PR outcome from the two `verification_runs`, store the derived classification plus the reason string.
* Historical retrieval ("similar verified bugs") queries `findings` where `verification_status='VERIFIED'` and feedback not rejected, matched by symbol/file/category first, embeddings optionally later.

---

## 7. Integrity, security and operations

1. **Isolation:** every new table carries `repo_id` and composite FKs to its parents (keep the existing pattern). Add a CI test that creates two repos with identical paths/names and asserts no query path returns cross-repo rows.
2. **Authorization:** the backend uses a privileged connection, so RLS alone does not protect you. Enforce `user → repo_ids` in the service layer (single accessor), *and* enable RLS with deny-by-default policies as defence in depth for any direct Supabase client access. Verify both.
3. **One MAIN, one active scan:** partial unique indexes (`one MAIN READY snapshot per repo`; `one RUNNING scan per repo`). Version activation and "which snapshot is live" must change in the same transaction.
4. **Delete behaviour:** align ORM and SQL on `ON DELETE CASCADE` for `repo_id` FKs, or decide on soft-delete for repositories. Test deleting a repository with data.
5. **Status vocabularies:** define once (Python Enum + CHECK) for `scan_status`, `snapshot.status`, `verification_status`. The current mismatch (`RUNNING`/`COMPLETED_WITH_ERRORS` vs `IN_PROGRESS`/`COMPLETED`) is the example to avoid.
6. **Migrations:** Alembic baseline from the live schema first; every change after that is a migration, never ad-hoc SQL in the dashboard.
7. **Write path performance:** `insert(model), rows` bulk inserts are right. For large repos consider `COPY`/`execute_values` and chunking by file batches; measure before optimising. Persist-time `ANALYZE` after a big scan keeps the planner honest for recursive queries.
8. **Retention:** PR snapshots deleted on close/merge (or after N days); `evidence_artifacts` have a retention policy; scan history is pruned.
9. **Secrets/code privacy:** the DB stores code *structure* (names, lines, docstrings), docstrings can contain sensitive text — treat the DB with the same access rules as the repo.

---

## 8. Migration order (smallest safe steps)

| # | Migration | Risk |
|---|---|---|
| 1 | Alembic baseline of the live schema; fix drift (ondelete, status CHECKs); drop `repository_database_registry` if unused | low |
| 2 | Add `files.is_test`, `git_blob_sha`; `symbols.body_hash`, `is_public`; add missing FK indexes; `pg_trgm` + search indexes | low |
| 3 | Resolution columns on `function_calls`/`relationships`; uniqueness for edges; `symbol_edges` view | low |
| 4 | `snapshots` table; backfill one `MAIN` snapshot per existing repo; add `files.snapshot_id` (NOT NULL after backfill), `change_type`, `old_path`; swap unique constraint | **medium** — touches the key everything references; do it on a copy first |
| 5 | `pull_requests`, `pr_revisions`, `webhook_deliveries` | low |
| 6 | `review_runs`, `findings`, `hypotheses`, `verification_runs`, `evidence_artifacts`, `finding_feedback` | low (new tables) |
| 7 | `symbol_embeddings` (pgvector) | low, optional |

Migration 4 is the one decision that is expensive to reverse. Prototype the effective-view queries on a copy with two overlapping PRs (including a rename and a deletion) **before** committing to it.

---

## 9. How to validate this design

* **Correctness:** a repo-isolation test, an "unchanged rescan touches zero rows" test, a "PR layer + MAIN = fresh full scan of the PR commit" equivalence test (the strongest check on the overlay: build the effective view for a PR, build a full scan of the PR head in a scratch repo, and diff the symbol/edge sets).
* **Performance:** measure p50/p95 for `get_callers`, `get_symbol`, search, and depth-3 impact analysis on your largest scanned repo; record row counts and index sizes. Only add materialisation/caching if these miss your target.
* **Quality:** resolution precision/recall on hand-labelled call sites, reported per confidence tier.

Open questions I could not settle from the code: whether the live DB's `imports`/`function_calls`/`parameters`/`variables` tables have indexes beyond the primary key, and which status CHECK constraints are actually installed. Run `\d+ <table>` in Supabase and compare to Section 5 before writing migration 2.
