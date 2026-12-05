# 22. Pre-M2 hardening report

Scope: the bounded hardening requested after M1 closure (parser isolation, authorization/config, migration 0008,
authorization freshness). Nothing was written to live Supabase, no live migration was applied, nothing was pushed.

## A. Parser resource isolation

**Root cause being contained.** tree-sitter `node.parent` is quadratic on flat error-recovery trees, so extraction time
grows quadratically on some malformed files (64 KB: 12.6 s; valid files are linear). The 5 MB file cap does not bound this.

**Mechanism.** Each file is extracted in a separate OS process (`python -m app.services.parser.worker`). The parent
waits on a pipe with a wall-clock deadline and on expiry sends SIGKILL to the worker's process group; threads in the
parent only wait, so no computation is left running. Defaults: 30 s per file, 1 worker, abandon the scan after 25 lost
workers (`ExtractionBudgetExceeded`, scan FAILED, previous snapshot untouched).

| Setting | Meaning |
|---|---|
| `PARSER_ISOLATION` | `off`/`0`/`false`/`no` runs in-process as before (default: on) |
| `PARSER_FILE_TIMEOUT_SECONDS` | per-file budget, 0 < t ≤ 3600 |
| `PARSER_WORKERS` | 1 to 32 |
| `PARSER_MAX_WORKER_LOSSES` | ≥ 1 |

Invalid values raise at scan start instead of silently using defaults. The budget covers file read and extraction, not
worker start-up. The worker gets a minimal environment (no `DATABASE_URL`, no GitHub secrets); replies are unpickled
with an allowlist of builtin containers and `parser_models` dataclasses only.

**Failure semantics (stale facts).** A timed-out or crashed file yields a FAILED record with `ExtractionTimeout:` or
`ExtractionWorkerCrashed:` in `parse_error`; the other files are extracted normally and in order.

| Situation | Result |
|---|---|
| new file fails | inserted as FAILED, no facts |
| known file fails, same blob sha as stored | stored facts kept (transient failure; the bytes are unchanged) |
| known file fails, bytes changed | old facts deleted, row FAILED, inbound references return to PENDING, file queued for re-resolution; counted in `facts_discarded` |

The scan summary states the number and names of timed-out files, of lost workers, and of files whose previous facts were
removed; scan status is COMPLETED_WITH_ERRORS. This **changes** the earlier behaviour that kept old data when a partial
file became unparseable; the old test encoded that and was replaced.

**Evidence.** `tests/unit/test_parser_isolation.py` (19 tests) and 4 integration tests in `test_step1_pipeline.py`:
enforcement (hostile file stopped in seconds, not ~20 s), recovery (idle-worker death replaced silently, mid-task kill
reported then next file works), cleanup (no worker survives context exit, exception or closed stdin), continued
processing, the pickle allowlist, secret-free environment, loss limit. Two mutations (kill never fires; deadline
ignored) were caught.

**Overhead on normal repositories** (gson, axios, zod; 1,187 files; single runs, indicative): results identical to
in-process for every file; wall time between −8 % and +6 % with one worker; 51 to 60 % faster with four workers.
Integration tests that scan pay about 0.2 s of worker start-up each.

**Not covered.** Memory limits per worker (a file can still allocate until the OS intervenes); the budget is
wall-clock, so a heavily loaded machine can time out a legitimate file (raise the budget). Windows is untested
(process-group kill is POSIX).

## B. Authorization and configuration

| # | Item | Change | Tests |
|---|---|---|---|
| B1 | Installation matching | Matched by immutable account **id** with `type == "User"` and not suspended, replacing login comparison; `/app/installations` is paginated (100 per page). | `test_github_identity.py` (9): recycled login, renamed account, Organization/Enterprise, suspended, malformed ids, pagination, no token minted for a non-matching installation |
| B2 | OAuth state | `OAuthStateStore`: expiry (600 s), single-use atomic consume, hard cap (10,000, oldest evicted); cookie must also match | `test_auth_hardening.py`: expiry, replay, bound, 32-thread consume succeeds exactly once, 16-thread issue stays bounded |
| B3 | Secure cookies | `Secure` by default; `COOKIE_SECURE=false` honoured only when `FRONTEND_URL` is local plain HTTP, otherwise startup fails | production default, forced-off rejected, local dev preserved, header asserted on the real route |
| B4 | CORS | `ALLOWED_ORIGINS` allowlist (default: the frontend origin); `*`, partial wildcards, paths, and plain `http` outside localhost are rejected at startup | real middleware: unlisted/suffix/`null` origins get no grant, including preflight |
| B5 | Organization installations | Not implemented, as instructed; separate milestone | |

**Identity mapping, verified rather than assumed** (GitHub REST docs, read by a subagent): the installation `account`
is a user object (`id`, `login`, `type`) or an enterprise object (`id`, no `login`/`type`); ids of different account
kinds are not guaranteed to be disjoint, so the `type` check is required, not decorative; `suspended_at` is documented.
Not verified: `GET /user/installations`, and the newer API version the docs quote (we pin `2022-11-28`).

**Known limits.**
* The OAuth state store is per process. Several server processes need a shared store (database) or sticky routing; the
  M2 design folds this into the job/ledger schema decision. A login flood can evict pending states (users retry); it
  cannot grow memory. There is no per-IP rate limit.
* `Secure` cookies on a non-local `http` frontend will not be sent by browsers; that is the point.
* B1 only affects `get_user_installation_repositories`; rows already in `user_repositories` are not revalidated
  (see D).

## C. Migration 0008 (permission hardening)

Adopted as `backend/migrations/versions/0008_permission_hardening.py` (down_revision `0007`); the `proposed/`
directory is gone. **Not applied to live.** Later migrations start at 0009 and set `down_revision = "0008"`
(a test enforces a single linear head).

**Local validation (not ORM-created schemas).**
* Fresh scratch database owned by a non-superuser role with Supabase-style default ACLs: `alembic upgrade` 0001→0007
  (7 steps), audit **26 problems** (the same count as live); one user row inserted; `upgrade head` → 0008; row counts
  of all 17 tables unchanged; audit **0 problems**; second `upgrade head` is a no-op; `alembic check` reports no
  model drift; `alembic heads` is `0008`.
* `patchproof_test` and the hardened simulation database upgraded to 0008 locally; both audit 0.

**Exact proposed changes to live** (all in schema `public`, as the migration role; idempotent; downgrade is a no-op):
1. `REVOKE ALL` on every non-extension function from `PUBLIC`, `anon`, `authenticated` (18 findings today).
2. `REVOKE ALL` on every table, view and sequence from the same; `ENABLE ROW LEVEL SECURITY` on every table, including
   `alembic_version` (1 finding).
3. `ALTER DEFAULT PRIVILEGES` of the migration role: nothing granted to `anon`/`authenticated` on new tables,
   sequences, functions in `public` (7 findings), plus a **global** revoke of `EXECUTE` from `PUBLIC` on that role's
   future functions (cannot be schema-scoped; affects other schemas that role creates in).

Expected effect on the backend: none, it connects as the owner. `service_role` is untouched.

**Residual concerns after 0008.**
* `supabase_admin` default ACLs grant to `anon`/`authenticated` in `public` (listed as INFO by the audit). A migration
  cannot change another role's defaults; objects created by that role (dashboard SQL editor, extensions) stay exposed.
* Whether `public` is exposed through the Data API is a dashboard setting that was not verified. If it is, 0008 plus RLS
  is the only barrier; consider removing `public` from exposed schemas.
* Extension-owned functions (e.g. pgcrypto) remain executable by PUBLIC by design.
* Every future table needs RLS enabled in its migration; defaults no longer grant access, but RLS remains a habit, so
  the audit should gate CI or deployment.
* `service_role` bypasses RLS: its key must never reach the frontend or logs.
* RLS is deny-all, not authorization: the backend works only as the owner or a BYPASSRLS role.

**Proposed deployment procedure (needs explicit approval).**
1. Back up (Supabase point-in-time or `pg_dump --schema-only` plus data), record `alembic current` (expect 0007).
2. `python -m scripts.permission_audit` against live read-only, save the output (expect 26 problems).
3. Run `alembic upgrade head` as the role that owns the objects (not a superuser if avoidable), `DB_SSLMODE=require`,
   one transaction; stop and roll back on any error.
4. Re-run the audit (expect 0, INFO lines for `supabase_admin` remain), `alembic current` = 0008.
5. Smoke test: sign in, list repositories, open a project, run a scan.
6. Rollback: the migration is permissive-to-restrictive only; restore from backup if the backend fails (no downgrade).

## D. Authorization freshness

Designed in `docs/23_M2_Incremental_Indexing_Design.md` (section on authorization freshness); implementation is due no
later than M4 and before any external deployment. Webhooks alone are not treated as sufficient.

## E. Validation

Strict backend suite: 1,405 tests (1,403 passed plus the two tests that encoded the old keep-stale-facts behaviour, since updated and re-run: pass) on both `patchproof_test` and the hardened simulation database (non-superuser `pp_owner`, schema at 0008); 0 skipped. Frontend: eslint clean, Vitest passes. No backend linter is configured.
