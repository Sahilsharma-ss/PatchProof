# 23. M2 design: incremental indexing, impact analysis, PR overlays, authorization freshness

Status: **design only**. No code, migration or live change accompanies this document. Statements marked **[verified]**
were checked in the code or database during this work; **[to verify]** are assumptions the first implementation stage
must confirm; **[target]** are goals, not measurements. Milestone names (M3, M4) are my proposal; adjust them.

## 1. Problem and what exists today

Today a webhook-less rescan re-reads the whole repository. Measured on a quiet machine **[verified, docs/20]**: a
no-change rescan of gson / zod / axios takes 3.0 / 8.5 / 3.1 s, of which parse ≈ 1.5 / 3.9 / 1.6 s and
`resolve_incremental` ≈ 1.4 / 4.3 / 1.3 s, although zero rows are written. The work is O(repository) for an empty change.

Reusable foundations **[verified]**:
* `files` carries `git_blob_sha`, `content_hash`, `parse_status`, `parser_version`, `change_type`, `old_path`;
  `snapshots` has `kind` MAIN/PR, `base_snapshot_id`, `base_commit_sha`, one MAIN per repo (partial unique index) and one
  RUNNING scan per snapshot; `repositories` has the immutable `github_repo_id`, `default_branch`, `installation_id`.
* `effective_files()` / `effective_symbols()` already define a PR layer as its own rows plus the base layer minus
  replaced/deleted/renamed paths (`change_type = 'DELETED'` and `old_path` act as tombstones). Nothing writes PR rows yet.
* `app/resolution/planner.py` already computes the dirty set for incremental **resolution**: PENDING / old-version /
  stale-candidate files, files rewritten by the scan, their reverse closure over stored dependency evidence, and a
  path-set-change rule; its soundness argument is "a resolver is a pure function of the layer" and the guard is a
  differential test. M2 reuses this rather than replacing it.
* Per-file parser isolation with kill-on-timeout and the stale-facts rule (docs/22, section A).

Gaps **[verified]**: `load_layer` raises `NotImplementedError` for PR layers (`app/resolution/loader.py`); the
in-process `_inflight` set in `ingest.py` makes a push arriving during a scan simply not happen; renames are not
detected; there is no webhook endpoint, delivery ledger or durable job queue; access links are never revalidated.

## 2. Goals, non-goals, principles

Goals: index a push by work proportional to the change; keep the stored graph **identical** to a fresh full index;
compute change impact separately from the graph; keep PR analysis from ever touching MAIN; recover from every failure
by falling back to a full index; bound how stale a user's repository access can be.

Non-goals for M2/M3: rename detection beyond delete+add (decided earlier; a cheap optimization is in 5.3), organization
installations, cross-repository graphs, semantic (type/dataflow) analysis beyond what resolvers already do.

Principles:
1. **Facts are canonical and reproducible.** The graph (files, symbols, edges, unresolved reasons) is a deterministic
   function of the git tree plus parser/resolver versions. Anything not reproducible from that does not live in the facts tables.
2. **Impact is derived.** Behavioral impact is stored apart, versioned, and can be thrown away and recomputed without
   changing a single fact.
3. **Git is the source of truth for what changed; the database is the source of truth for what was indexed.** The delta is
   computed as *tree in git* vs *tree recorded in the database*, so a missed webhook or force push cannot corrupt it.
4. **Fail toward more work, never toward stale facts.** Over-approximating the dirty set is safe; under-approximating is the bug.
5. **State only moves forward to a fetched tip.** Webhook payloads are hints.

## 3. Architecture

```
GitHub ── webhook ──► [Receiver] ──► webhook_deliveries (ledger, dedupe) ──► index_jobs (durable queue)
                                                                                  │ SELECT … FOR UPDATE SKIP LOCKED
 [Reconciler: periodic] ───────────────────────────────────────────────────────►  │
                                                                                   ▼
                                                                         [Worker: one job at a time per repo]
   1 Sync        git fetch tracked branch → target commit T
   2 Plan        tree(T) vs recorded tree → Added / Modified / Deleted (+ metadata-only changes)
   3 Parse       only Added ∪ Modified (isolated, budgeted) → FileInfo
   4 Apply       single transaction: lock, CAS on generation, replace file facts, symbol diff, invalidate
   5 Resolve     planner dirty set (existing) ∪ newly-resolvable set, still inside the transaction
   6 Verify      invariants + tree digest; commit = atomic publication
   7 Impact      (separate job, own tables, never blocks 6)
 PR events ─► same queue, kind PR_OVERLAY ─► overlay snapshot (isolated from MAIN, section 9)
```

Parsing (the slow, failure-prone step) happens **before** the transaction opens; the transaction does only database work
(measured resolve cost is the dominant DB phase, section 12), which keeps it short and makes the commit the publication point.

### 3.1 Job queue (durable, PostgreSQL)

`index_jobs(job_id, repo_id, kind, target_ref, target_sha NULL, base_snapshot_id NULL, status, priority, attempts,
max_attempts, run_after, lease_owner, lease_expires_at, dedupe_key, payload jsonb, last_error, created_at, finished_at)`.
* kind: `INCREMENTAL`, `FULL`, `PR_OVERLAY`, `RECONCILE_REPO`, `RECONCILE_INSTALLATION`, `IMPACT`.
* Claim: `UPDATE … WHERE job_id = (SELECT job_id FROM index_jobs WHERE status='QUEUED' AND run_after <= now()
  ORDER BY priority, created_at FOR UPDATE SKIP LOCKED LIMIT 1) RETURNING *`, setting a lease. The worker heartbeats;
  an expired lease returns the job to QUEUED with `attempts+1` (crash recovery). Retries use backoff via `run_after`;
  past `max_attempts` the job is FAILED and the repository is marked degraded (section 10).
* One active job per (repo, lane): partial unique index on `(repo_id, lane) WHERE status = 'RUNNING'`; lane = `MAIN` or
  `PR:<n>`. Different PRs run in parallel, MAIN is serial.
* **Coalescing, not dropping:** queued MAIN jobs for the same repo collapse into one (the newest). A push during a scan
  leaves one QUEUED job that runs afterwards. This replaces the in-process `_inflight` set.
* The job never indexes the sha in the payload. It fetches the tracked branch and indexes whatever the tip is **now**.

### 3.2 Webhook receiver and ledger

* Verify `X-Hub-Signature-256` (HMAC-SHA256 over the raw body, constant-time compare) before parsing; cap body size;
  reject unknown event types cheaply; respond 2xx quickly after the ledger insert (acknowledge fast, work later).
* `webhook_deliveries(delivery_id PK = X-GitHub-Delivery, event, action, github_repo_id, installation_id, received_at,
  signature_ok, payload_digest, outcome, job_id)`: `INSERT … ON CONFLICT DO NOTHING` makes redelivery idempotent.
* **Out-of-order safety** follows from principle 5: a stale `push` event only enqueues "sync the tracked branch"; the
  job observes the real tip. The generation counter (5.5) refuses any apply based on an out-of-date base.
* Ignored by design: pushes to untracked branches (tracked branch = `repositories.tracked_branch`, defaulting to the
  GitHub default branch, refreshed by reconciliation).
* Webhooks are an *accelerator* only. Indexing correctness and authorization bounds (section 10) hold without them: the
  reconciler enqueues a `RECONCILE_REPO` job periodically and on any detected gap.

## 4. Change detection (git fetch and commit diff)

1. `git fetch` of the tracked branch into the repository's bare workspace (existing `git_workspace.py`). Shallow
   history is allowed only while the recorded base commit is available; otherwise deepen or go to fallback (section 11).
2. **Fast path:** if the stored base commit B is present, `git diff-tree -r -z --raw --no-renames B T` gives
   Added / Modified / Deleted paths with blob shas and modes without reading file contents. `--no-renames` is deliberate:
   renames are treated as delete+add (earlier decision).
3. **Authoritative check:** the plan is only trusted after reconciliation with the database listing:
   `git ls-tree -r -z T` ↔ `files(path, git_blob_sha)`. Any difference between "diff-tree result applied to the stored
   tree" and `ls-tree(T)` means the stored tree was not at B (missed update, failed job, manual edit). Then the plan is
   *recomputed from the listing* (this is also the only path needed when B is unreachable after a force push or gc).
   Cost: O(n) metadata for n files, no parsing (milliseconds to low seconds; **[target]**).
4. Classification per path: `ADDED` (not in DB), `MODIFIED` (blob sha differs), `UNCHANGED` (skip entirely), `DELETED`
   (in DB, not in tree). Mode-only changes, symlinks, submodules (gitlinks are skipped, recorded as UNSUPPORTED) and
   files over the size cap are classified without parsing.
5. A tree digest (hash of the sorted `(path, blob_sha)` list for indexed paths) is computed from git and compared with
   the digest recomputed from the database after apply; stored in `snapshots.tree_digest`.

## 5. Graph maintenance (the canonical, differentially tested part)

### 5.1 Parse only what changed
`Added ∪ Modified` go through the existing isolated extractor. Files with `parser_version` below the current one are
added to the parse set (existing behaviour, kept). A file whose extraction fails follows the stale-facts rule: same
blob → keep facts; changed blob → remove facts, mark FAILED, re-link inbound references.

### 5.2 Deleted and renamed files
Deleted: remove the file's facts; every inbound reference (calls, imports, relationships, entity references) to its
symbols returns to PENDING through the existing `reset_stale_*` triggers **[verified they exist; to verify they cover
every reference table]**; the path-set-changed flag is set (planner rule 4). Rename: delete + add, so symbols in the
renamed file get new identities and inbound references are re-resolved. Acceptable cost: correctness is unaffected.

### 5.3 Optional optimization: move detection by blob sha
If an added path has the same `git_blob_sha` as a deleted path in the same delta, the facts can be moved (update
`file_path`, `module_name`) instead of re-parsed. Module names usually change with the path, which changes what imports
resolve to, so the moved file still enters the dirty set. Worth doing only if measurements show rename-heavy commits
matter; off by default; the differential test must pass with it on.

### 5.4 Symbol-level comparison
Per changed file, compare old and new symbols by a **stable key** `(file_path, container qualified name, kind, name,
disambiguator)` where the disambiguator is the ordinal among same-named siblings (overloads, redefinitions). Three
hashes per symbol: `signature_hash` (name, parameters, return annotation, modifiers, visibility, bases),
`body_hash` (hash of the normalized subtree: comments, whitespace and positions removed), `decl_hash` (both).

| Old vs new | Class | Consequence |
|---|---|---|
| key absent → present | ADDED | newly-resolvable detection (5.6) |
| present → absent | REMOVED | inbound references to PENDING; impact source |
| signature_hash differs | SIGNATURE_CHANGED | references re-resolved; impact source (contract) |
| only body_hash differs | BODY_CHANGED | edges *out of* the symbol re-resolved; inbound references stay valid; impact source (behavior) |
| both equal, position moved | MOVED | update line numbers only; no invalidation |
| both equal | UNCHANGED | nothing |

Today a rewritten file's child rows are replaced as a unit **[to verify in stage S0]**, so unchanged symbols get new
ids and every inbound reference is reset. The design requires symbol ids to be **preserved across edits for UNCHANGED /
MOVED / BODY_CHANGED keys** (update in place by key), so inbound references to symbols that did not change shape are not
invalidated. This is the main source of savings and needs `symbols.symbol_key` plus the three hashes (section 8).

### 5.5 Invalidation and re-resolution
Reuse the planner's dirty-set contract (section 1) with the symbol delta as a more precise seed:
1. **Seed 1:** references whose target is a REMOVED or SIGNATURE_CHANGED symbol (indexed lookup on `target_symbol_id`).
2. **Seed 2:** all references *originating in* rewritten files (they were re-extracted).
3. **Seed 3 (reverse dependency):** files whose stored evidence consulted a rewritten, added or deleted file: the existing
   reverse closure over dependency evidence. Results whose consulted list was truncated at `MAX_CONSULTED` are always re-resolved.
4. **Seed 4 (newly resolvable):** see 5.6.
5. Re-resolve exactly the union with the existing language resolvers; store only rows that differ (existing behaviour).

Atomicity and concurrency: step 4 of the pipeline runs in one transaction that (a) takes `pg_advisory_xact_lock(repo)`,
(b) checks `snapshots.index_generation = expected` (compare-and-swap; mismatch aborts and requeues), (c) applies facts,
(d) resolves, (e) re-checks invariants and the tree digest, (f) increments the generation and `commit_sha` and commits.
Readers on READ COMMITTED see either the old or the new state, never a mixture, because nothing is visible before the commit.
Residual issue: a UI that makes several requests may straddle a commit; responses carry `commit_sha`/generation so the
client can detect it. If a delta is too large for one transaction (threshold 5.7) the full-rebuild path builds a shadow
snapshot and swaps it in one statement instead of holding a huge transaction.

### 5.6 Newly resolvable references
A reference that was UNRESOLVED, AMBIGUOUS, EXTERNAL or resolved to a *worse* candidate can change when a symbol is
added or a module appears. Detection: for each ADDED (or renamed-in) symbol, look up not-EXACT references by name
(`called_name` / import name / entity name) through a partial index on non-EXACT references, then add their files to the
dirty set; when the **set of paths** changed, apply the existing rule (re-resolve all imports of the language first, add
files whose import results changed). Over-approximation by name is intended (names collide; the resolver decides).

### 5.7 Complexity (n files, Δ changed files, s symbols/file, m references/file, k = size of the dirty closure)
| Step | Cost |
|---|---|
| plan (ls-tree vs DB) | O(n) metadata, no parsing |
| parse | O(Δ · size) for valid input; quadratic risk on pathological files is bounded by the per-file budget |
| symbol diff and persist | O(Δ · s) |
| seed lookups | O((removed + changed + added symbols) · log) with indexes |
| closure | O(k · m); worst case k = n when a hub file (shared utilities) changes, which equals today's cost |
| verify | O(Δ) invariants plus O(n) digest |

Honest limit: the closure is file-level (the evidence stores consulted *files*), so a change to a widely imported file
re-resolves many files even if few of its symbols changed. Symbol-level evidence is a later refinement (stage S3b),
justified only if measurements show hub files dominate. **[target]** no-change push: zero parse, zero rows written, under
1 s on the three benchmark repositories (versus 3 to 8.5 s today); single-file edit: parse of one file plus the closure.

## 6. Behavioral impact analysis (separate from graph maintenance)

Graph maintenance answers "what are the facts". Impact analysis answers "which parts of the program could behave
differently because of this change". They share the edges but nothing else: impact is computed from the symbol delta over
the stored graph, written only to its own tables, versioned (`analysis_version`), and never changes a fact. A bug in
impact analysis can therefore never corrupt the RKB, and impact can be recomputed or discarded freely.

### 6.1 Inputs and channels
Seeds are the changed symbols with their class from 5.4. Each seed injects an impact on a **channel**:
`CONTRACT` (signature, visibility, removal, inheritance change) or `BEHAVIOR` (body change). Edges followed in reverse
(callee → caller, overridden → overrider/user, base → derived, imported symbol → importer, referenced entity → referrer)
are the resolved edges of the graph **plus** the unresolved/ambiguous references whose name could match a changed symbol
(uncertain edges, kept with a flag so uncertainty is explicit).

### 6.2 State and fixpoint
Per `(symbol, channel)` a state in a finite lattice `NONE < UNCERTAIN < IMPACTED`, with a reason (the first edge that
raised it) and a distance. Propagation along an edge uses a monotone transfer function `f(edge kind, channel, state)`.
The algorithm is a depth-first traversal with an explicit stack and a state map:

```
visit(node, channel, state, via):
    if state <= current[node, channel]: return            # nothing new; this is what terminates cycles
    current[node, channel] = join(current[node, channel], state); record reason/via/distance
    for each reverse edge e of node:
        s2 = f(e, channel, current[node, channel])
        if s2 is not NONE: push (e.source, channel', s2)
```
A node reached again with a **strictly higher** state is revisited and re-propagates ("revisit when new impact
information arrives"); otherwise the visit is cut. States only rise in a finite lattice, so every cycle terminates, and
because `f` is monotone the result is the least fixpoint, independent of visit order, which makes DFS order a pure
performance choice (and makes the result testable against a simple worklist implementation).
Cost: O((V_r + E_r) · H) with V_r, E_r the reachable part and H the lattice height (small constant); not O(repository).

### 6.2.1 Where propagation may stop (only when proven) and where it must continue
Stop (sound, each needs its own unit test showing it never stops where a dependency exists):
* **No semantic change:** `body_hash` and `signature_hash` equal (comments, whitespace, formatting, line moves).
* **CONTRACT channel across a caller that does not re-expose the contract** in typed languages: a changed signature
  breaks direct users (they are IMPACTED) but propagates further only through symbols whose own signature, override
  relationship or forwarded arguments (`*args`, spread, generic pass-through) mention it.
* **No incoming edges, resolved or uncertain, and not part of the repository's public surface** (not exported, not
  public API, no reflection/dynamic-dispatch markers): the change reaches nothing inside the analysed code.
Continue conservatively (mark UNCERTAIN, keep traversing) when: dynamic dispatch, reflection, `eval`, decorators or
annotations that register behavior, dynamic imports, string-keyed lookup, call through an unresolved receiver, an
AMBIGUOUS edge, a PARTIAL or FAILED file (incomplete facts), or any file whose extraction is incomplete.
**BEHAVIOR changes in v1 propagate to all callers**: statically proving that a caller's result does not depend on a
callee's changed behavior needs semantic analysis that this system does not have, and guessing would produce missed
impact. Cost control is by distance/size budget: when a budget is hit, the frontier is recorded as `TRUNCATED` ("possibly
impacted beyond here") rather than silently dropped. Precision is reported, never traded against recall silently.

### 6.3 Output
`impact_runs(run_id, repo_id, base_snapshot, head_snapshot_or_commit, analysis_version, status, budgets, started/finished)`
and `impact_nodes(run_id, symbol_id, channel, state, reason_edge, distance, truncated)`. Queried by the PR and commit views.

## 7. Differential testing against fresh full indexing

* **Canonical dump** of a snapshot, excluding ids and timestamps: per file `(path, content_hash, parse_status)`, per
  symbol its stable key and hashes, per edge `(source key, target key, kind, resolution, method, reason_code)`, per
  unresolved reference its reason. Two snapshots are equal iff their dumps are equal.
* **Property test:** generate random edit sequences on fixture repositories (add, modify, delete, rename, move between
  directories, break/fix syntax, change a shared utility, add a symbol that resolves a previously unresolved call, edit
  inside a cycle, mode change). After **every** step: incremental result == fresh full index of the same commit
  (exact equality, no tolerated differences). Sequence count and shrinking on failure are fixed in S0.
* **Replay test on real history:** gson, zod and axios, N consecutive commits each, incremental vs full at every k-th.
* **Fault injection:** kill -9 the worker at each pipeline phase; duplicate, reordered and concurrent webhook
  deliveries; parser timeout mid-delta; GitHub fetch failure; two workers racing for one repo. Final state must equal
  the no-fault run.
* **Metrics** (recorded per scan, as approved earlier): files parsed, files skipped by plan, symbols added/removed/
  changed, edges invalidated, references re-resolved, rows written, DB statements, wall time per phase.

## 8. Schema changes (to be numbered from 0009; none applied)

Every new table: RLS enabled, no API-role grants (0008's default privileges also cover this); `scripts/permission_audit.py`
must report 0 problems after each migration.

| Migration (proposal) | Changes |
|---|---|
| 0009 queue and ledger | `index_jobs`, `webhook_deliveries`; `repositories.tracked_branch`, `index_health` (`OK`/`DEGRADED`/`REBUILDING`), `last_synced_at` |
| 0010 versioned snapshots | `snapshots.index_generation`, `tree_digest`; widen `kind` for shadow builds (`REBUILD`, `RETIRED`) with the one-MAIN index kept; `scans.job_id`, `scans.base_commit_sha` use |
| 0011 stable symbols | `symbols.symbol_key`, `signature_hash`, `body_hash`; index `(repo_id, snapshot_id, symbol_key)`; partial index on non-EXACT references by name |
| 0012 impact | `impact_runs`, `impact_nodes` (section 6.3) |
| 0013 authorization freshness | `github_installations`, `user_repositories.verified_at/source/revoked_at`, `repositories.access_state` (section 10) |
Overlay needs no new tables: `effective_files()` and PR snapshots already model it (section 9).

## 9. PR overlay isolation

* A PR is `snapshots.kind = 'PR'` with `base_snapshot_id`/`base_commit_sha`. Its own rows contain **only changed paths**
  (ADDED / MODIFIED / DELETED tombstone / `old_path` for a rename); everything else is read through `effective_files()`.
* **MAIN is never written by a PR job.** All writes carry the PR `snapshot_id`; the resolver for a PR reads the layered
  view (MAIN ∪ overlay − tombstones) and writes results only for overlay files. References *from MAIN files* that would
  resolve differently under the PR are not stored; they are discovered virtually by the impact traversal over MAIN's
  edges starting at the overlay's changed symbols.
* `load_layer` gains a PR mode that reads `effective_files(snapshot_id)`; the `NotImplementedError` at
  `app/resolution/loader.py:40` is removed only when this is implemented and tested.
* Enforcement tests: (1) checksum of every MAIN-snapshot row before/after any PR job is identical (property test over
  random PRs); (2) retrieval with the MAIN snapshot id never returns overlay rows; (3) a PR job running during a MAIN
  update sees one consistent base (it records `base_commit_sha` and refuses to apply if MAIN's generation moved, then rebases).
* **Base drift:** when MAIN advances, open PR overlays are marked `base_stale` and a `PR_OVERLAY` job recomputes the
  overlay against the new MAIN (cheap: the overlay is small). PR closed or merged: overlay deleted after a retention period.
* Forks: fetch `refs/pull/<n>/head` from the base repository; no credentials for the fork are ever needed.

## 10. Authorization freshness policy (requirement D)

**Problem [verified]:** `user_repositories` rows are created at clone time and never revalidated. Access revoked on
GitHub, an installation removed, or a repository made private to someone stays visible in PatchProof indefinitely.
Webhooks cannot close this: deliveries can be lost, delayed or disabled, and a permission change for one user often
produces no event we receive. The policy therefore bounds staleness **without** relying on any event.

**Definitions.** A link `(user, repo)` is *fresh* if it was verified within `AUTH_TTL`. A link older than `AUTH_MAX_STALE`
is never honoured. Reads use the link only while fresh.

**Mechanism (all four are required; none alone is sufficient):**
1. **Read-time enforcement (the guarantee).** `authorize_repository` requires a fresh link; a stale one triggers a
   bounded-time revalidation (short timeout). Success refreshes `verified_at`; a definitive "no access" revokes the
   link (`revoked_at`) and returns the same 404 as an unknown repository; an *inconclusive* check (GitHub unreachable)
   keeps access only until `AUTH_MAX_STALE` (proposal: TTL 15 min, hard cap 24 h; configurable per visibility), then denies.
   Worst-case exposure after revocation is therefore `AUTH_TTL` while GitHub is reachable and `AUTH_MAX_STALE` during an outage.
2. **Login-time revalidation:** on every sign-in, the user's repository links are re-derived from GitHub, not accumulated.
3. **Webhooks as accelerators:** `installation` (deleted, suspend, unsuspend), `installation_repositories` (removed),
   `repository` (privatized, deleted, transferred), `member`/`membership`/`team` events mark affected links for
   immediate revalidation or revocation. Recorded in the ledger; never the sole source of truth.
4. **Periodic reconciliation:** a `RECONCILE_INSTALLATION` job per installation (proposal: hourly) lists the
   installation's repositories and compares them with `repositories` and `user_repositories`; installation gone or
   suspended → all dependent links revoked; repository missing → its links revoked and its indexing jobs cancelled;
   repository visibility changes are applied. Also refreshes `default_branch` and `tracked_branch`.

**Consequences of revocation:** session-independent (checked on every request), indexing for a repository with no valid
link or installation is paused (`access_state = REVOKED`), derived data is retained for a grace period then purged, and
every transition is written to an audit trail.

**Open decision D-1 (needs your input, and verification against GitHub's documentation before implementation).** What
exactly can we verify *per user*? The installation token proves the **app** still has access to a repository, not that
this **user** does. Options: (a) store a GitHub App user-to-server token (expiring, with refresh token) encrypted at rest
and call user-scoped endpoints; this reverses the current choice to keep no user token; (b) use an installation-token
endpoint that reports a user's permission on a repository (collaborator permission), if the app's permissions allow it
**[to verify]**; (c) accept installation-level verification only, which cannot detect a user removed from a repository
while the app stays installed. I recommend (b) if verified, else (a); (c) alone does not meet requirement D.

**Delivery.** M2: this policy. M3: ledger, webhook receiver and installation table (no authority granted to webhooks).
M4 at the latest and **before any external deployment**: read-time TTL enforcement, login-time re-derivation and
reconciliation, with the tests below as the release gate. Tests: a fake clock; every state transition (installation
removed or suspended, repository removed or privatized, user removed) with and without the webhook delivered; a dropped
webhook is caught within the bound; GitHub outage honours `AUTH_MAX_STALE`; revoked link gives the unknown-repo 404.

## 11. Full-index fallback and recovery

Triggers (each recorded in `index_jobs.payload.reason`): base commit missing or unreachable; tree-digest mismatch after
apply; delta above a threshold (proposal: more than 30 % of files, to be tuned from measurements); invariant failure;
repeated job failure; parser or resolver major version bump; periodic verification disagreeing with the stored tree;
operator request.
* **Full rebuild** builds a `REBUILD` snapshot from the tree with the same pipeline, runs verification, then swaps it for
  MAIN in one statement; readers see the old MAIN until the swap. A failed rebuild leaves MAIN untouched.
* **Failure recovery:** a failed incremental transaction rolls back completely (nothing partial is ever visible); a crashed
  worker's lease expires and the job re-runs idempotently (CAS on generation); a poisoned job ends FAILED and sets
  `index_health = DEGRADED` with the reason surfaced in the API and UI, while the last good MAIN keeps serving.
* **Self-check:** a scheduled `RECONCILE_REPO` computes the tree digest from git and the database, and on a sample
  schedule compares the incremental graph with a scratch full index (differential check in production, with budget).

## 12. Edge cases checklist

Force push / rewritten history; branch deleted or default branch renamed; empty repository; repository transferred or
renamed (keyed by immutable `github_repo_id`, not name); submodules and symlinks; file type or mode change; case-only
rename; non-UTF-8 paths and content; binary and oversized files; generated and vendored directories; merge commits;
shallow clones and garbage-collected objects; workspace corruption (re-clone); duplicate or overloaded symbols; PARTIAL
and FAILED files in the dependency closure (incomplete facts keep their dependents dirty); cyclic imports and call
cycles; simultaneous MAIN and PR jobs; webhook storms (coalescing); GitHub API outage or rate limiting; clock skew
(leases use database time); a push arriving mid-scan; parser/resolver version change mid-delta.

## 13. Implementation stages (M3 proposed; M3 is not started)

| Stage | Content | Exit test |
|---|---|---|
| S0 | canonical dump and differential harness against **today's** scan; verify items marked [to verify] (symbol id behaviour, trigger coverage); stable symbol keys and hashes (0011) | harness reports 0 diffs for full-vs-full and rescan-vs-full on fixtures and the three real repos |
| S1 | `index_jobs`, ledger, webhook receiver, worker loop with lease/retry/coalescing; no indexing change | duplicate/out-of-order/concurrent delivery tests; HMAC tests; kill -9 recovery |
| S2 | git sync, tree plan, parse delta, single-transaction apply with CAS and verification; deleted files; no rename detection | no-change push does zero parse and zero writes; differential suite green |
| S3 | symbol diff, targeted invalidation, newly-resolvable detection, hub-file measurements | differential suite green with property-based edits; metrics recorded |
| S4 | fallback, shadow rebuild and swap, degraded state, scheduled verification | fault-injection suite; forced fallback paths |
| S5 | impact analysis (own tables, API) | soundness tests for every stop rule; worklist-equivalence test |
| S6 | PR overlay and layered resolution, base drift handling | MAIN-checksum isolation property test; consistent-base test |
| S7 | authorization freshness mechanism (decision D-1 first) | section 10 test matrix; **gate before external deployment** |
Proposed mapping: M3 = S0 to S4 (plus the S1 ledger part of authorization), M4 = S5 to S7. If your M4 differs, S7 still
must land no later than M4 and before external deployment.

## 14. Acceptance criteria (a stage is not done until its criteria pass)

1. **Equivalence:** across at least 500 random edit sequences on fixtures and N commits of each real repository, the
   incremental graph equals the full-index graph after every step; zero tolerated differences (N fixed in S0).
2. **Proportional work:** no-change push: 0 files parsed, 0 rows written, under 1 s on the three benchmark repositories
   **[target]**; single-file edit: files parsed == 1 plus dirty-closure resolution; closure size and time reported.
3. **Atomicity:** during a concurrent apply, a reader polling invariants (no reference to a missing symbol, counts
   consistent) never observes a violation; a forced failure at any phase leaves the previous state byte-identical.
4. **Idempotency and ordering:** duplicated, reordered and concurrent webhook deliveries yield the same final state as
   one in-order delivery; a stale event cannot move the index backwards.
5. **Recovery:** every fallback trigger in section 11 has a test; killing the worker at each phase recovers without manual action.
6. **Isolation:** MAIN row checksums unchanged by any PR job (property test); no overlay row is returned for a MAIN query.
7. **Impact soundness:** on synthetic repositories with a constructed oracle, every dependent symbol is reported
   (recall 1.0 for CONTRACT and BEHAVIOR seeds); each stop rule has a test where removing the rule's condition makes the
   test fail; truncation is explicit; precision is reported but not gated. Real-repository precision is **not** claimed.
8. **Authorization:** section 10 test matrix passes; the exposure bound equals the configured `AUTH_TTL` in the fake-clock test.
9. **Security:** webhook signature, replay and oversized-body tests; no secrets in worker environments; permission audit 0 problems after each migration.
10. **Operations:** the metrics in section 7 are emitted per job; a runbook documents degraded-state handling.

## 15. Decisions needed from you and risks

* **D-1** per-user access verification method (section 10). Blocks S7, not S0 to S6.
* **D-2** apply model: single transaction with CAS (proposed) versus per-row validity generations. Proposed is simpler
  and correct while the DB phase stays short; revisit if S2 measurements show long transactions.
* **D-3** symbol identity key (5.4) and whether ids must survive edits. Proposed yes.
* **D-4** deployment topology: a separate worker process (needed for kill-based isolation and queue leases) and, with it,
  moving OAuth state from process memory to the database or a signed stateless design before more than one API process.
* **D-5** impact analysis scope for v1 (contract and behavior channels; no dataflow).
* **Risks:** the file-level dirty closure may be broad for hub files (mitigation: S3 measurements, symbol-level evidence);
  symbol-key stability for languages with weak naming (anonymous functions, JS object-literal methods); resolver changes
  invalidating the "pure function of the layer" assumption the planner relies on; impact false positives inflating reports.

## 16. What this document does not claim

No timings for the new pipeline exist; every [target] is a goal. Impact precision and recall on real code are unmeasured.
GitHub API details for D-1 are unverified. The behaviour of existing triggers and symbol-id replacement is to be
confirmed in S0 before the stages depending on them begin.
