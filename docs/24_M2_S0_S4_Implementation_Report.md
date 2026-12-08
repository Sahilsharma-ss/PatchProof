# 24. M2 stages S0–S4: incremental indexing engine (implementation report)

Scope: S0–S4 of `docs/23_M2_Incremental_Indexing_Design.md`, with decisions D1–D5 and the ten design corrections.
Everything is committed locally (9a860ee … S4). **Nothing was pushed, no live Supabase migration was applied, nothing was
written to live data, no public deployment was enabled.** S5 (impact analysis), S6 (PR overlay) and S7 (authorization
freshness, D1) are not started.

## 1. What was built

| Stage | Result | Main files |
|---|---|---|
| S0 | Canonical snapshot dump (every retrieval-visible table, locations, metadata, evidence, unresolved references; ids normalised) and a differential harness: incremental result vs a fresh full index. Fixed pre-existing nondeterminism (candidate rank sorted by UUID). | `app/indexing/canonical.py`, `tests/integration/indexing/harness.py`, `edits.py` |
| S1 | Durable job queue (coalescing partial unique indexes, `SKIP LOCKED` claims, fence counter per claim, DB clock only, reaper), webhook ledger with atomic insert-and-enqueue (HMAC-SHA256), separate worker process (D4). Migrations 0009, 0010. | `queue.py`, `webhooks.py`, `worker.py`, `routes/webhooks.py` |
| S2 | Tree-vs-database plan (git blob sha), parse only added/modified/retry files, one apply transaction (snapshot row lock, compare-and-swap on `index_generation`, lease verification, tree-digest verification before publish), retry policy for failed files (D2, corrections 5, 7). | `plan.py`, `engine.py` |
| S3 | Declaration digests; body-only edits update symbols in place (stable ids, D3); gated re-resolution closure; name seeds. Differential tests exposed two gating gaps (line numbers in evidence; parse-status flips), both fixed. | `digests.py`, `resolution/service.py`, `planner.py`, `repository_persistence.py` |
| S4 | Fallback to a full **shadow rebuild** and atomic swap; recovery handlers; health flag; reconcile. | `engine.py`, `worker.py`, `resolution/loader.py` |

### Architecture as built
* **Delta**: tree on disk (blob sha of file bytes) vs `files(path, git_blob_sha)`. Parsing happens outside the transaction;
  publication is one transaction: lock the MAIN row, check generation (CAS), check the lease, write, delete, resolve,
  verify the tree digest equals the digest of the disk tree, publish with generation + 1.
* **Correctness stance (correction 1, 9)**: the closure of files to re-resolve is conservative. Any interface change
  (declarations including positions, imports, non-local variables, parameters, file status) seeds re-resolution of every
  file that mentions the changed names or depends on the changed files, **including references that were EXACT**.
  A body-only edit is recognised only when the digest is identical *and* the file previously parsed (PARSED/PARTIAL) *and*
  its parser version is current. Anything else takes the full path.
* **Fallback to rebuild (S4)** when: a FULL job is requested; the stored tree digest no longer matches the database
  (changed outside the engine); at least `INDEX_REBUILD_MIN_FILES` (200) files and more than `INDEX_REBUILD_SHARE` (50 %)
  changed; or the verification step raises `TreeMismatch` (nothing published, a FULL job is queued).
  A rebuild creates a `REBUILD` snapshot with the same pipeline, then in one transaction fences the lease, retires MAIN
  and promotes the shadow (generation + 1). A failed rebuild deletes the shadow and leaves MAIN untouched; a crashed
  earlier shadow is deleted at the next rebuild. Old rows are reclaimed after the swap.
* **Health**: `repositories.index_health` is `REBUILDING` during a rebuild, `OK` after any successful publication,
  `DEGRADED` after a failed rebuild or a job that exhausted its retries. Losing the lease or generation race restores the
  previous value (it is not data degradation). The last good MAIN keeps serving in every case.
* **Reconcile**: syncs the tracked branch, compares without parsing, enqueues INCREMENTAL on drift or FULL on an untrusted
  baseline; does nothing when in sync.
* **Request-wide consistency (correction 4)**: retrieval already runs each request in a REPEATABLE READ, READ ONLY
  transaction; a test holds such a transaction open across a rebuild swap and checks that later queries still see the old
  snapshot and its rows, while a new request sees the new one.

### Contract changes that are visible outside the indexer
* A FAILED file now has `files.git_blob_sha` set (the retry policy needs it to tell "same bytes" from "changed bytes").
  Retrieval returns it as `blob_sha`. **It identifies the source bytes only.** Whether facts exist is `parse.status` /
  `parse.complete`; consumers must not infer parse success from `blob_sha`. Documented in `schemas.py` and
  `docs/06_Retrieval_Layer_Design.md`; the retrieval test asserts both together.
* Files whose bytes changed and now fail to parse lose their old facts (the stale-facts rule from the hardening step).
* Snapshot kinds `REBUILD` and `RETIRED` exist (migration 0010); `SNAPSHOT_KINDS` and the shape constraint in the ORM were
  aligned with the migration. They are transient and never returned by retrieval (retrieval selects `kind = 'MAIN'`).

## 2. Correctness results

Method: after each step of a random edit sequence, the incremental result is dumped canonically and compared with a fresh
full index of the same tree (`diff_dumps`); any difference fails the test.

| Check | Result |
|---|---|
| Randomized differential, python + javascript projects, **100 seeds × 10 steps** (whole `tests/integration/indexing`) | 243 passed |
| Real repositories, 40 consecutive commits each, incremental vs fresh full index at the tip | gson, zod, axios: **IDENTICAL** |
| Strict backend suite (`--require-db`, no skips), `patchproof_test`, parser isolation off | 1,460 passed (after fixing two regressions, below) |
| Same suite on the hardened simulation DB as non-superuser `pp_owner` (schema 0010) | 1,460 passed |
| Same suite with parser isolation on (default), `patchproof_test` | 1,460 passed |
| Frontend: Vitest 78/78, eslint clean | passed |
| Gating mutation (name seeds disabled) | all tests still passed: seeds are **not proven necessary** (kept as a conservative safeguard) |

Defects found by the work itself (not by luck): UUID-dependent candidate order (S0); line numbers and parse-status flips
missing from the digest (S3, found by the differential tests); body-only files wrongly counted as closure seeds, which
defeated the optimisation (S3); and, in the first full-suite run since S1, two regressions: a parser-stale file was updated
in place so its inbound references stayed resolved (now never body-only), and the blob-sha contract above.

Proven by tests: lease fencing (expired worker cannot publish, including through a rebuild swap); concurrent claims give
each job to one worker; webhook ledger and enqueue are atomic; retry policy for failed files; fallback triggers; shadow
swap atomicity; failure cleanup and health transitions; handler recovery after `TreeMismatch`; reconcile.

## 3. Performance (single runs on a developer laptop, indicative)

| Repository | Files | Fresh full index | No-change commit | Median commit (40-commit replay) | Max |
|---|---|---|---|---|---|
| gson | 271 | 13.9 s | 0.08 s | 4.5 s | 5.9 s |
| zod | ~601 | 25.2 s | 0.14 s | 6.4 s | 9.4 s |
| axios | ~311 | 13.7 s | 0.08 s | 0.08 s (most commits touch no indexed file) | 4.5 s |

Body-only edit of a hub file (gson `TypeToken.java`, positions preserved): **1.09 s** total. Interface-changing edits:
4.7–5.0 s (gson). **Interface-changing commits have an O(repository) floor of about 4–9 s**: loading the layer, building the
resolver and a wide dirty closure through hub files dominate (resolve is 85–95 % of the time; parse is milliseconds). So
the gain over a full index is about 3–4× for such commits and about 100–200× for commits that change nothing or only bodies.

## 4. Remaining limitations

1. **Resolve floor** (above). A symbol-level refinement of the closure is possible but not done; it must keep the
   differential guarantee.
2. **Name seeds unproven necessary**: no scenario required them. They cost little; revisit if they hurt.
3. The **legacy `ingest`/`run_parse_stage` path** (still used by the onboarding route) does not update `tree_digest` or
   `index_generation`, so the next engine run treats the baseline as untrusted and performs one full shadow rebuild.
   Safe, but costs one rebuild.
4. **No per-worker memory limit** for parser processes (wall-clock budget only); Windows is untested.
5. **No production sampled differential check**: the differential comparison runs in tests and replays, not continuously.
6. **OAuth state store is per process** (hardening report); several API processes need a shared store.
7. Rebuild thresholds (200 files, 50 %) are reasoned defaults, not tuned on measurements.
8. Measurements are single runs on one machine, three repositories, Python/JavaScript/Java only for real-world replays;
   the randomized generator covers Python and JavaScript.
9. `REBUILD` snapshots are resolved with the MAIN loader; PR layers remain unimplemented (S6).
10. Not started by design: S5 impact analysis, S6 PR overlay (corrections 2, 3, 6 and 9 land there), S7 authorization
    freshness (D1: installation-token collaborator verification if GitHub supports it, else encrypted expiring user tokens).

## 5. Acceptance runs

Results are in the table in section 2 and in `docs/19_Test_Baseline.md`. The permission audit was not re-run, as agreed.

## 6. Readiness for S5/S6 and agent tools

* Stable symbol ids on body-only edits (D3), `index_generation` and `tree_digest` give impact analysis and PR overlays a
  consistent base to pin to (correction 3: S6 will invalidate or version overlays by base generation).
* The canonical dump and differential harness are reusable for overlay-vs-fresh checks in S6.
* Existing retrieval APIs are unchanged apart from the documented `blob_sha` presence on failed files.
