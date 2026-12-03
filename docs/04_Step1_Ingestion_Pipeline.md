# Step 1: GitHub → workspace → database → scan → status

Status: implemented and tested on a local PostgreSQL 17 and once end to end on Supabase
(real FastAPI app, real database, CityMatch as the "remote"; GitHub itself was faked because
the OAuth login needs a browser).

## Data flow

```
Dashboard ──POST /api/repositories/{github_id}/clone──▶ routes/repositories.py
   │                                                       │ 1. user must be logged in            (deps.current_user -> sessions table)
   │                                                       │ 2. repo must be in the user's GitHub App installation
   │                                                       │ 3. token limited to this one repository
   │                                                       │ 4. upsert repositories + user_repositories   (repo_registry)
   │                                                       │ 5. claim the repo in this process (ingest.try_begin)
   ◀──────────────── 202 + status ─────────────────────────┘ 6. start background task
   │
   │  background: ingest.ingest_repository(repo_id, token)
   │    a. prepare_snapshot      MAIN snapshot (BUILDING, placeholder sha); a FAILED one goes back to BUILDING
   │    b. git_workspace.sync    workspaces/<owner>/<name>: clone into a temp dir + atomic rename, or
   │                             fetch + reset --hard + clean; core.symlinks=false; token only in a header
   │         failure ─────────▶  record_failed_scan: first time -> snapshot FAILED, later -> stays READY
   │    c. repositories.last_fetched_at = now()
   │    d. run_parse_stage       Scan RUNNING (committed) -> ParserManager -> persist_parse_result
   │                             new files in ONE batch insert, changed files per file, removed files deleted
   │                             Scan COMPLETED / COMPLETED_WITH_ERRORS, snapshot READY + commit sha
   │
   └──GET /api/repositories/{github_id}/status (poll)──▶ repo_registry.get_status
        NOT_STARTED · PREPARING · SCANNING · READY · FAILED   (+ counts and last scan summary)
```

## New files

| File | Job |
|---|---|
| `app/deps.py` | `get_db`, `current_user` (login required, 401 otherwise) |
| `app/services/session_store.py` | upsert user, create/lookup/delete sessions (only a SHA-256 of the cookie token is stored) |
| `app/services/repo_registry.py` | upsert repository, link user, access check, status summary |
| `app/services/git_workspace.py` | safe workspace paths, clone/update, symlink and token protection |
| `app/services/ingest.py` | the background job that ties clone and scan together; never raises, records every outcome |
| `tests/integration/test_step1_pipeline.py` | 39 tests (below) |

## Changed files

| File | Change |
|---|---|
| `app/routes/auth.py` | in-memory `user_sessions` replaced by the `sessions` table; GitHub user token no longer kept (nothing used it) |
| `app/routes/repositories.py` | clone returns **202** immediately and runs in the background; new `/status`; no longer returns the server path; calling again refreshes instead of 409 |
| `app/services/parse_stage.py` | `record_failed_scan` for failures before parsing starts |
| `app/services/repository_persistence.py` | batch insert for new files; Core insert instead of ORM bulk insert |

## Decisions

- One clone per repository (`workspaces/<owner>/<name>`), shared by every user. Access is decided by `user_repositories`, not by who cloned.
- The clone is read-only for us, so "update" means make it equal to the remote (fetch + hard reset + clean).
- Clone into a temp directory and rename, so two simultaneous requests cannot leave a half clone.
- `core.symlinks=false` on every checkout: a symlink in a cloned repo becomes a text file and cannot point the parser at server files.
- The installation token goes in an HTTP header (never in the URL, command line or stored config) and is scrubbed from stored error text.
- `repositories.clone_url` in the database is the source of truth; the clone's `origin` is re-pointed to it on every update.
- A failed refresh never takes a READY repository offline; it only adds a FAILED scan row.
- Status of an unknown repository and of one the user may not see are both 404.

## Measured (CityMatch: 30 files, 46 symbols, 376 calls, from this machine to Supabase in Singapore)

| | SQL statements | Time |
|---|---|---|
| first scan, before | 342 | 31.8 s |
| first scan, after batch + Core insert | 30 | 5.6 s |
| re-ingest, nothing changed | 14 | 3.4 s |

Each statement is a network round trip (about 0.35 s from here). Git itself takes 0.5 s. Row counts are identical before and after.

## Tests (76 in total, all passing; 39 are new for this step)

Sessions (4) · repository registry (3) · workspace (15: 9 unsafe-path cases, safe path, clone then update,
local junk discarded, symlink, token not leaked, two simultaneous clones) ·
ingest (9: first scan, no-change rescan, add/modify/delete, broken file, failed first clone then retry,
failed refresh keeps data, two threads at once, claimed repo skipped, batch rollback + fallback) ·
HTTP API (8: login required, me/logout, full pipeline, refresh, two users share one clone, hidden status,
inaccessible repo refused, unreachable remote shows FAILED).
They run against a database named by `DATABASE_URL_TEST` and refuse to run if the app's engine points anywhere else.

Deliberate-breakage checks (each was caught by a test, then reverted): session expiry ignored, access check always true,
failed clone not recorded, batch insert without savepoint, symlink protection missing.

## Not done / not verified

- GitHub OAuth login, the real GitHub App token, and a real `https://github.com` clone were not exercised (faked).
- The frontend still prints "Successfully cloned" right after the 202 and does not poll `/status`.
- `oauth_states` is still an in-memory set (breaks with more than one server process).
- The in-process `_inflight` guard is per process; the database (one RUNNING scan per snapshot) is what protects multiple workers.
- Background tasks run inside the web process; a restart during a scan leaves a RUNNING scan that is reclaimed after one hour.
- No size or file-count limit on repositories; the 600 s clone timeout is the only cap.
- Webhooks (push to default branch -> rescan) are not wired.
- Existing clones created by the old route keep working (same path), but are re-pointed and hard-reset on first refresh.
- The `name` field of `/api/auth/me` now equals the login (the users table has no display-name column).
