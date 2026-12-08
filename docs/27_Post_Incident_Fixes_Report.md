# 27. Post-incident fixes (follow-up to docs/26)

Nothing was pushed; no live migration was applied (no schema change was needed). Live data written: only the scans/snapshots of
SmartEcommerseDB created by the real-flow verification below (an incremental refresh and an explicit full rebuild of identical data).

## 1. Server virtual environment and startup validation
Actual interpreter: `/Users/ashirwadkumar/Desktop/Patch Proof/.venv/bin/python3` (Python 3.13.0, `include-system-site-packages = false`).
Before: 3 pinned packages missing (`sqlglot`, `tree-sitter-css`, `tree-sitter-html`), `tree-sitter` 0.27.0 (pinned 0.26.1) and 17 other
newer-than-pinned packages. Repaired with `pip install -r requirements.txt -c requirements.lock.txt` (the lock is a *constraints* file;
docs/26 said `-r requirements.lock.txt`, which also works but is not the documented form). Pre-repair freeze:
`~/PatchProofBackups/venv-freeze-before-lock-install-20261205.txt`. pip still warns that `pydantic-settings 2.16.3` wants
`python-dotenv>=1.2.2` (the lock pins 1.2.1); nothing in the backend imports pydantic-settings.

`app/dependency_check.py`, run at API start (`app/main.py`) and worker start: missing pinned package = error; parser-defining
package (`tree-sitter*`, `sqlglot`) at another version = error (grammar changes change extracted facts, docs/19); other drift =
warning; a registered extractor whose module exists but cannot load = error (cpp/go/rust are registered but not implemented: ignored).
`DEPENDENCY_CHECK=strict` (default) refuses to start, `warn` logs, `off` skips. `/api/health` reports `dependencies: ok|degraded`.
7 unit tests. While the venv was still stale, strict mode took down the user's `--reload` server on the next reload; after the repair
a reload brought it back (`/api/health` -> dependencies ok).

## 2. Refresh and rescan now uses the durable queue
`POST /api/repositories/{id}/clone` verifies access, registers the repository and **enqueues** a job (INCREMENTAL, or FULL with
`?full=true`, priority 50) and returns 202 immediately with `job_id`; no background task, no inline scan, no GitHub token minted in
the request. A worker (`python -m app.indexing.worker`) claims it, mints its own repository-scoped token, syncs and runs
`index_workspace` (incremental, or shadow rebuild). Repeated clicks coalesce; FULL supersedes a queued INCREMENTAL.
Status: `state` is SCANNING while a MAIN job is queued/running (old data keeps serving), PREPARING for a first index, FAILED when a first
index exhausts retries; `job` {kind, status, attempts, error} is included. UI: "Full rebuild" button in project settings.
`ExtractorUnavailable` is recorded as a FAILED scan, marks the repository DEGRADED and fails the job at once (retrying cannot help).
`app/services/ingest.py` is no longer used by any route (kept for its tests and the legacy path).
**Operational consequence: without a running worker a refresh stays queued.** Start one next to the API.

## 3. Scan history survives a rebuild
The shadow-rebuild swap re-points the retired MAIN's non-running scans to the new MAIN in the same transaction. Test:
`test_rebuild_keeps_the_scan_history_of_the_replaced_main`. History already lost for CityMatch (`5a1e9735`) before this fix is gone
from the database; it still exists in `supabase-public-pre-citymatch-rebuild-20261205-220543.dump` and could be re-inserted on request.

## 4-5. Live verification with the real server interpreter
Run with the `.venv` interpreter, the real route handler, the real GitHub App and live Supabase (authentication bypassed through a
dependency override for the existing user), plus a real worker process started with the same interpreter:

| step | result |
|---|---|
| POST /clone (incremental) | 202 in 4.0 s (GitHub access check); job queued; worker: COMPLETED, `+0 ~0 =11 -0`, counts 11 files / 410 symbols |
| POST /clone?full=true | 202; worker: shadow rebuild, FULL `+11`, counts 11 / 410, generation 3 |
| scan history | 1 -> 2 -> 3 rows: nothing lost across the rebuild |
| `scripts.live_retrieval_check` | all checks passed, SmartEcommerseDB included (11 files, 410 symbols, 226 calls, 11 imports) |

## 6. Queue capabilities (tests in `tests/integration/indexing/test_queue_capabilities.py`, `test_s1_queue.py`)
Confirmed by tests: several workers claim distinct jobs (`SKIP LOCKED`); jobs of different repositories run in parallel; one
repository runs MAIN and every PR lane concurrently (a barrier proves overlap) but only one job per lane; repeated PR pushes coalesce
and the newest target wins; FULL supersedes a queued INCREMENTAL of the same repository only; failures retry with exponential
backoff, then FAILED + repository DEGRADED; a failed job overtaken by a newer one is SUPERSEDED, not duplicated; expired leases are
reaped and fenced.
Gaps, not fixed: a *running* job is not cancelled when a newer push arrives (the old build finishes, then the new one runs); no
global or per-repository concurrency cap beyond worker count; one job per worker process; the `kind` CHECK constraint (0009) lists
fixed kinds, so a new kind such as `AI_REVIEW` needs a migration (or reuse `payload`), to be approved before live. The queue itself
is reusable for review orchestration: lanes, coalescing, leases and retries do not depend on the job kind.

## 7. GitHub webhook / real PR triggering (read-only queries with the app's JWT)
* App `patch-proof`: **subscribed events: none**; permissions: `contents: read`, `metadata: read` only.
* `GET /app/hook/config` and `/app/hook/deliveries`: **404**, i.e. the app has no webhook configured.
* `GITHUB_WEBHOOK_SECRET` is **not set** locally, so `POST /api/webhooks/github` answers 503 by design (fail-closed).
* The backend side exists and is tested: signature check, ledger, push -> INCREMENTAL, pull_request -> PR_OVERLAY, closed -> cleanup.
Remaining for real PR triggering: (1) give GitHub a public HTTPS URL for the API (deployment or a dev tunnel; public deployment
was not enabled, as instructed); (2) enable the webhook on the App with a generated secret and set `GITHUB_WEBHOOK_SECRET`;
(3) subscribe to `push` and `pull_request` and add the `Pull requests: read` permission (installations must accept it; later
`write`/`checks: write` for comments); (4) run a worker; (5) an API that serves PR layers (`require_current` + `apply_overrides`);
(6) test against a real PR (the `refs/pull/<n>/head` checkout has only been tested against a local origin).
