# 28. GitHub App webhook setup and real pull request test (CityMatch)

State when this was written (read-only audit of the app `patch-proof`, 2026-12-05): permissions `contents: read`, `metadata: read`;
**no event subscriptions, no webhook URL, no webhook secret** (`GITHUB_WEBHOOK_SECRET` unset, so the endpoint answers 503 by design).
The backend side exists and is tested (HMAC verification, ledger, queue, push / pull_request / installation handling).

## 1. What you configure

| Setting | Value | Why |
|---|---|---|
| Webhook URL | `https://<public host>/api/webhooks/github` | the only public endpoint; everything else needs a login cookie |
| Webhook secret | a random 32+ byte string you generate (`openssl rand -hex 32`) | the backend rejects any delivery whose `X-Hub-Signature-256` does not match; with no secret it refuses everything |
| Content type | `application/json` | the receiver parses JSON |
| SSL verification | enabled | |
| Repository permission: **Contents** | Read-only (already) | fetch the branch and `refs/pull/<n>/head` |
| Repository permission: **Metadata** | Read-only (already) | mandatory; also needed for the Repository event |
| Repository permission: **Pull requests** | **Read-only (new)** | required to subscribe to `pull_request` events |
| Subscribe to events | **Push**, **Pull request**, **Repository** | push updates MAIN; pull_request builds/updates/removes PR layers; repository feeds authorization freshness |
| Installation events | `installation` / `installation_repositories` are delivered to a GitHub App's webhook (verify in the app's *Advanced → Recent deliveries* after you suspend/unsuspend once; the reconciler and read-time checks cover you if they are not) | authorization freshness (S7) |

Not needed: Checks, Issues, Administration, Members, write access of any kind. PatchProof never writes to GitHub in this milestone.

**Important: changing permissions makes GitHub ask the installation owner to accept them.** After saving the new "Pull requests: read"
permission, open `https://github.com/settings/installations` → patch-proof → **Review request** → accept. Until then the
installation keeps the old permissions and pull_request events are not delivered for it.

## 2. Public HTTPS endpoint without deploying publicly

You said public deployment stays off. Two ways to get a temporary HTTPS URL for development; pick one.

**A. smee.io (recommended for development; nothing of yours is exposed).** GitHub posts to a public smee channel; a small client on your
machine forwards each delivery to `http://localhost:8000/api/webhooks/github`. Your server never listens on the internet. Caveat: the
payload (repository names, commit shas, PR titles) passes through smee.io's servers and the channel URL is a bearer secret, so use it for
the CityMatch test only and do not put a private repository's sensitive data through it. Forged deliveries fail the HMAC check.

```bash
npx smee-client --url https://smee.io/<your-channel> --target http://localhost:8000/api/webhooks/github
```
(create the channel by opening https://smee.io/new and copying its URL).

**B. A tunnel (cloudflared / ngrok).** Gives a public HTTPS hostname that forwards to your local server, which makes your *whole* local
API reachable from the internet while it runs. The webhook route is HMAC-protected; the rest requires a session cookie, `Secure` cookies
and the CORS allowlist still apply, but this is the closest thing to a public deployment. Stop the tunnel when the test is over.

## 3. Backend configuration

In `backend/.env` (never commit it; never paste the secret into chat):

```
GITHUB_WEBHOOK_SECRET=<the same value you typed into the GitHub App>
```
Restart the API. `GET /api/health` should still be `healthy`. Optional tuning: `AUTH_TTL_SECONDS` (default 900), `AUTH_MAX_STALE_SECONDS`
(default 86400), `AUTH_RECONCILE_SECONDS` (default 3600).

**Run the worker too** (indexing and PR layers are built by the worker, not the API), with the repaired interpreter:

```bash
cd backend
"/Users/ashirwadkumar/Desktop/Patch Proof/.venv/bin/python" -m app.indexing.worker
```

## 4. Apply the migration first (needs your approval)

The code reads columns added by migration **0013** (`user_repositories.verified_at/revoked_at/source`, `repositories.access_state`). The live
Supabase database is at 0012. Until 0013 is applied there, **the live backend fails on every authorized request**. Deploying S7 therefore
requires the approved procedure used for 0007–0012 (backup, restore-verify, apply with `lock_timeout`, permission audit). It has not been applied.

## 5. Verify the wiring before the real PR

1. GitHub App → **Advanced → Recent deliveries**: the setup `ping` should show `202` (a `401` means the secrets differ, `503` means the backend has no secret).
2. Push a commit to CityMatch's tracked branch: the delivery shows `202`; the worker log shows an INCREMENTAL job; `GET /api/repositories/<id>/status` returns to READY with a new commit.
3. A delivery you want to repeat: **Redeliver**. The ledger answers `duplicate` and enqueues nothing.

## 6. The real pull request test (CityMatch)

Use a throwaway branch. Record MAIN's state first so "unchanged" is checkable:

```bash
# a baseline fingerprint of MAIN (read-only)
psql "$DATABASE_URL" -Atc "select commit_sha, index_generation, tree_digest from snapshots where kind='MAIN' and repo_id=(select repo_id from repositories where full_name ilike '%citymatch%')"
```

| Step | You do | Expected |
|---|---|---|
| 1 opened | push `test/pr-a` with a small change (edit one function body, add one file) and open a PR against the tracked branch | delivery `pull_request/opened` → job `PR_OVERLAY` lane `PR:<n>` → `GET …/pulls/<n>/status` = `CURRENT`; `…/changes/files` lists exactly your files; MAIN fingerprint unchanged |
| 2 updated | push another commit to the PR branch | `synchronize` → the layer is rebuilt; `head_sha` changes; a request pinned to the old `?head_sha=` returns `409 PIN_MISMATCH`; MAIN unchanged |
| 3 merged | merge the PR | `push` to the tracked branch → INCREMENTAL on MAIN (generation +1); `closed` → the PR layer is deleted (`…/pulls/<n>/status` → 404); MAIN now contains the change; only the changed files were re-parsed |
| 4 closed unmerged | open a second PR `test/pr-b`, then close it without merging | `closed` → layer deleted; MAIN fingerprint identical to before the PR (generation, commit, tree digest) |
| 5 stale layer | while PR-b is open, merge PR-a (or push to MAIN) | PR-b's layer is `STALE` (requests answer `409 STALE_OVERLAY`), is requeued by the worker, becomes `CURRENT` again against the new generation |

During the test watch: the worker log, **Recent deliveries**, `select kind,lane,status,attempts,last_error from index_jobs order by created_at desc limit 10`,
and the `webhook_deliveries` ledger. Keep notes of anything unexpected; do not "fix" it by editing rows.

## 7. Endpoints you will use

All under `/api/repositories/<github repo id>/pulls` (logged-in cookie): `GET ""` (layers), `/{n}/status`, `/{n}` (summary), `/{n}/changes/files`,
`/{n}/changes/symbols`, `/{n}/overrides`, `/{n}/symbols/{id}/relationships`, `/{n}/impact`, and the effective view `/{n}/{tree,files,file,file/symbols,file/source,symbols/search,symbols/{id},symbols/{id}/source}`.
Pins: `?head_sha=<40 hex>` and `?base_generation=<n>`.

## 8. Implementation results (S7 + PR retrieval)

Strict backend suite (repaired venv, `patchproof_test` at 0013): **1,597 passed**, 0 skipped. Frontend: eslint clean, Vitest 78/78.
New tests: `tests/integration/retrieval/test_pr_retrieval.py` (16: effective view, overrides, pins, staleness, isolation, authorization) and
`test_s7_authorization.py` (24: fake-clock matrix, webhooks with and without delivery, outage cap, reconciler, worker, HTTP 404 parity, GitHub verifier on a mock transport).
Not done: migration 0013 on Supabase (needs approval), the live real-PR test, D-1 collaborator-permission verification (organisation support).
Environment note: the repaired venv contains `httpx2` (via `langsmith`), which changes Starlette TestClient cookie semantics; one auth test was made independent of it.
