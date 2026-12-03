# Frontend ↔ backend API contracts

Part 1 lists the endpoints the frontend **uses today**. Part 2 lists endpoints the planned pages **need but do not exist**. Those are proposals for the backend to implement, not existing APIs. The frontend never invents data for them; it shows an unavailable state (see `src/components/common/PlannedPage.jsx`).

All requests use `credentials: "include"` (session cookie). Errors are FastAPI-style `{ "detail": "message" }`. The base URL comes from `VITE_API_URL` (default `http://localhost:8000`).

---

## 1. Endpoints in use

| Endpoint | Used by | Notes |
|---|---|---|
| `GET /api/auth/github/login` | `authService.loginWithGitHub` | Browser redirect, not fetch. Ends at `FRONTEND_URL/dashboard` |
| `GET /api/auth/me` | `AuthContext` | `{ authenticated, user: { id, login, name, avatar_url } }`; 401 = logged out |
| `POST /api/auth/logout` | `AuthContext.logout` | |
| `GET /api/repositories` | `repositoryService.listRepositories` | `{ total, repositories: [{ id, name, full_name, private, description, language, default_branch, html_url, installation_id }] }` |
| `POST /api/repositories/{id}/clone` | `cloneRepository` (wizard, "Refresh and rescan") | Newer backend: **202** `{ message, repository, status }`. Older backend: 200 `{ message, repository, local_path, commit_sha }` with no status; the wizard then reports "Repository cloned — indexing not yet available" |
| `GET /api/repositories/{id}/status` | wizard polling, project pages | see below; **404 = not connected for this user** (or an older backend) |

`{id}` is the GitHub repository id. The frontend uses the same id as the project id in URLs (`/projects/:projectId`).

### `GET /api/repositories/{id}/status`

```json
{
  "repository": "owner/name",
  "github_repo_id": 123,
  "state": "NOT_STARTED | PREPARING | SCANNING | READY | FAILED",
  "commit_sha": "40-hex or null",
  "ready_at": "ISO time or null",
  "last_fetched_at": "ISO time or null",
  "counts": { "files": 30, "symbols": 46 },
  "last_scan": {
    "status": "RUNNING | COMPLETED | COMPLETED_WITH_ERRORS | FAILED",
    "type": "FULL | INCREMENTAL | PR_OVERLAY",
    "started_at": "ISO", "completed_at": "ISO or null",
    "files_added": 0, "files_updated": 0, "files_unchanged": 0, "files_deleted": 0, "files_failed": 0,
    "error": "text or null"
  }
}
```

`counts` is null until READY. `last_scan` is only the **latest** scan. A failed first clone appears as `state: FAILED` with `last_scan.error` starting `clone/update failed`; the wizard uses that prefix to mark the clone stage (not the parse stage) as failed.

### Derived on the frontend (to be replaced)

"My projects" has no endpoint. `projectService.listProjects` calls `GET /api/repositories`, then `/status` for each repository (concurrency 4) and treats 404 as "not connected". Replace with `GET /api/projects` below.

---

## 2. Needed, not implemented (proposals)

Paginated lists use `?page=&page_size=` and return `{ items, total }`. Every `{id}` is the project (GitHub repository) id, and the backend must authorize each request against the user's repository access.

### Projects and activity
- `GET /api/projects` → `[{ id, repo: <same as /api/repositories item>, status: <same as /status> }]` (one call instead of N+1)
- `GET /api/projects/{id}` / `PATCH` (name, description, review configuration) / `DELETE` (disconnect only; never touch the GitHub repository)
- `GET /api/activity?limit=` → `[{ id, type, project_id, at, title, detail?, link? }]`
- Dashboard metrics: `GET /api/summary` → `{ connected_repositories, active_pull_requests, completed_reviews, verified_findings, critical_unresolved }`. Any field may be null = unavailable.

### Scans
- `GET /api/projects/{id}/scans` → items of `{ scan_id, type, snapshot_kind, commit_sha, started_at, completed_at, status, files_discovered, files_processed, symbols_extracted, references_extracted, errors }`
- `GET /api/projects/{id}/scans/{scanId}` → adds `language_distribution`, `failed_files [{path, error}]`, `skipped_files`, `log`

### Knowledge base and graph
- `GET /api/projects/{id}/files` → file tree `[{ path, language, parse_status, is_test }]`
- `GET /api/projects/{id}/files/content?path=&commit=` → source read from Git at the indexed commit (source is not stored in the database)
- `GET /api/projects/{id}/symbols?q=&type=&file=&language=` → `[{ symbol_id, name, qualified_name, type, file_path, start_line, end_line }]`
- `GET /api/projects/{id}/symbols/{symbolId}` → parameters, parent, imports, callers, callees; every relation carries `resolution: EXACT | INFERRED | AMBIGUOUS | EXTERNAL | UNRESOLVED | PENDING`
- `GET /api/projects/{id}/graph?mode=files|calls|inheritance&node=&depth=` → bounded `{ nodes: [{id, kind, label}], edges: [{source, target, kind, resolution}] }`. Must cap the size; the UI never loads a whole repository graph.

### Pull requests
- `GET /api/projects/{id}/pull-requests?state=&review_status=&author=&q=`
- `GET /api/projects/{id}/pull-requests/{number}` → `{ number, title, author, state: open|merged|closed, source_branch, target_branch, base_sha, head_sha, merge_sha, created_at, updated_at, html_url, body, files_changed, additions, deletions, overlay_status, reviews: [...] }`
- `.../files` → `[{ path, change_type: ADDED|MODIFIED|DELETED|RENAMED, old_path?, patch }]`
- `.../impact` → `{ changed_symbols, callers, callees, tests, broken_references, indirect }`, each relation with `resolution`
- `POST .../reviews` → starts a review run
- PR state (GitHub) and review state (PatchProof) are separate fields. A merged PR is never implicitly "verified".

### Reviews, findings, verification
- `GET /api/projects/{id}/reviews` → `[{ review_id, pr_number, head_sha, trigger: manual|pr_opened|pr_updated|scheduled, started_at, completed_at, status: queued|running|completed|partial|failed|cancelled|outdated, findings, verified_findings }]`
- `GET /api/projects/{id}/reviews/{reviewId}` → header, `stages` (the 10 pipeline stages, each `{ name, status, started_at, duration_ms, summary?, error? }`), `agents` (security, logic, regression), `summary` counts. User-facing summaries and real tool results only, never hidden model reasoning.
- `GET /api/projects/{id}/findings?severity=&verification=&category=&file=&status=`
- Finding: `{ id, title, severity, verification: verified|not_reproduced|unverified|inconclusive, category, file, line, symbol, description, expected, observed, impact, evidence, limitations, code: {start_line, lines[], highlight[]}, test: {file, name, code, purpose, expected, result}, comparison: { baseline: {sha, result, duration_ms, output}, pr: {...} }, remediation: { summary, diff? } }`
- `PATCH /api/findings/{id}/feedback` `{ status: accepted|rejected|investigating|resolved|false_positive }`. Stored separately from `verification`.
- Verification classification (computed by the backend, shown as-is):

| Baseline | PR | Classification |
|---|---|---|
| pass | fail | potential_regression |
| fail | fail | potential_preexisting_issue |
| fail | pass | potential_improvement |
| pass | pass | not_reproduced |
| environment/dependency error | | inconclusive |

### Versions and snapshots
- `GET /api/projects/{id}/snapshots` → MAIN snapshot and PR overlays (`pr_number`, `base_sha`, `head_sha`, file counts by change type, status)
- `GET /api/projects/{id}/versions` → indexed commits with message, author, scan

### Auth (not implemented)
Google sign-in, email/password sign-up and login, password reset, session list. The UI shows these as unavailable (`AUTH_METHODS` in `services/authService.js`); flip the flag when the backend exists.

### Webhooks
`POST /webhooks/github` (signature-verified) for `pull_request` and `push` events, so PR lists and rescans update without a manual click.

---

## Security notes for the backend

- Authorize every project request against `user_repositories`; return 404 (not 403) for repositories the user may not see.
- Treat repository source, logs and AI text as untrusted: the frontend renders them as text and must never inject them as HTML.
- No secrets reach the frontend: only `VITE_*` variables are bundled, and none may hold keys or tokens.
