# 33. Review jobs: running agents from the PR workflow

Status: **Stages 1–7 implemented.** Migration 0018 applied to Supabase on 2026-12-13 (approved). Stage 8 (live validation) in preparation: OWNER roles (§6b) and the free provider tier for opted-in public repositories (§6c) added.
Migration 0018 is applied to the local test database only. It is **not** applied to Supabase.

Scope: run the existing `ReviewOrchestrator` (Logic Agent V3 today; Security, Test and Patch agents later) automatically after a
pull request layer is built, through the existing durable queue. No new service, queue or retrieval path.

---

## 1. Where this fits

```
GitHub ── pull_request ──> POST /api/webhooks/github ──> webhook_deliveries + pr_states + PR_OVERLAY job   (one transaction)
                                                                    │
                                     indexing worker ── PR_OVERLAY ─┤ build_overlay (READY) → impact run
                                                                    │ maybe_enqueue_review  (best effort; never fails the overlay)
                                                                    ▼
                                                     AGENT_REVIEW job, lane REVIEW:<n>
                                                                    │
                                       review worker ── AGENT_REVIEW┤ handle_agent_review
                                                                    │   policy check → system_access → ReviewOrchestrator.run(
                                                                    │   trigger=WEBHOOK) with a FencedReviewStore and a lease-lost
                                                                    │   cancel check → agent_reviews / agent_runs / agent_findings
                                                                    ▼
                                             review sweep (review worker, every REVIEW_SWEEP_SECONDS): enqueues
                                             what the best-effort enqueue missed
```

The trigger point is `engine.handle_pr_overlay`, right after `build_overlay` returns. At that point the layer is READY and the
impact run has been attempted. Enqueueing inside the webhook is too early (no layer yet). Enqueueing inside the overlay's publish
transaction is also too early (no impact yet), and it would make indexing depend on agents.

## 2. Stage 0 decisions (from the project owner, 2026-12-13)

| Decision | Implementation |
|---|---|
| `AUTO_REVIEW` off by default, set by environment | `AUTO_REVIEW=1` enables both the post-overlay enqueue and the sweep. Off: nothing is enqueued automatically |
| Skip draft PRs until they are ready for review | `pr_states.is_draft` (from webhooks). Drafts are not enqueued, and a queued job skips them. `ready_for_review` already rebuilds the layer, which then enqueues |
| No automatic review of a base-only rebuild when the head is unchanged | A head that already has a *conclusive* review (section 4) is never reviewed again automatically |
| Only OWNER may trigger a review manually | Stage 6 (API). Not implemented yet |
| Provider configurable; tests use mocked providers | `create_provider()` (LLM_PROVIDER …) in the handler; tests inject a `ScriptedProvider` through `provider_factory`. No test makes a paid call |

## 3. Components

| Piece | File | Notes |
|---|---|---|
| Migration 0018 | `migrations/versions/0018_agent_review_jobs.py` | `index_jobs_kind_check` + `AGENT_REVIEW`; `agent_reviews.job_id`, `job_fence` (+ index), index on `(repo_id, pr_number, head_sha)`; new table `pr_states` |
| Job kind | `app/indexing/queue.py` | `AGENT_REVIEW` in `KINDS`; `cancel_queued`; the reaper settles abandoned reviews |
| Review jobs | `app/agents/orchestration/jobs.py` | settings, policy (`review_decision`), `enqueue_review`, `maybe_enqueue_after_overlay`, `sweep`, `handle_agent_review` |
| Fenced publication | `app/agents/usage/store.py` | `ReviewStore.publish()` for authoritative writes; `FencedReviewStore` checks the job lease in the same transaction |
| Cancellation | `app/agents/usage/metered.py`, `orchestration/review.py`, `core/errors.py` | `cancel` callable checked before every LLM call, every tool-call batch and every agent; `RunCancelled` stops the review |
| Trigger | `app/indexing/engine.py` | after a successful overlay build: best-effort enqueue; on close: cancel queued review jobs |
| PR state | `app/indexing/webhooks.py` | `pr_states` upsert (draft, open/closed, head, GitHub `updated_at`), `converted_to_draft` recorded, close cancels queued reviews |
| Worker | `app/indexing/worker.py` | `run_once(kinds=…)`, `--kinds` / `WORKER_KINDS`, review failures never mark the repository DEGRADED, configuration errors are fatal, the review sweep |

## 4. Rules

**Conclusive review.** A review with trigger WEBHOOK or MANUAL at the same head whose status is terminal and whose reason is not
retryable. The retryable reasons are `STALE_SNAPSHOT`, `WORKER_LOST`, `LEASE_LOST` and `PUBLICATION_FAILED`. A review stopped
by one of these never happened in a useful sense, so the head is still owed a review. `COMPLETED`, `BUDGET_EXHAUSTED`, `FAILED`
(model or agent error) and other `INCOMPLETE` reasons are conclusive. Re-running them would usually spend the same money for the
same result. A user can re-run them by hand once Stage 6 exists.

**`review_decision(repo, pr, head)`.** It returns a skip reason, or nothing when the review should run:

| Reason | When |
|---|---|
| `PR_STATE_UNKNOWN` | no `pr_states` row (a PR opened before 0018 and silent since): conservative, the next delivery creates the row |
| `PR_CLOSED` | `state = CLOSED` |
| `DRAFT` | `is_draft` |
| `HEAD_MOVED` | the webhook already reported a newer head than the layer's: the newer layer enqueues its own review |
| `ALREADY_REVIEWED` | a conclusive review exists at this head |
| `ATTEMPTS_EXHAUSTED` | `REVIEW_MAX_ATTEMPTS_PER_HEAD` (3) automatic reviews at this head already: bounds spend on a PR whose base keeps moving |
| `JOB_FAILED` | a review job for this head ended FAILED (for example the provider is not configured): no automatic retry loop |

**Lanes.** Review jobs use lane `REVIEW:<n>`, separate from `PR:<n>`. A review that takes minutes never delays re-indexing a
new head. A review whose layer moves stops with `STALE_SNAPSHOT` (pinning), and the new layer's review is queued behind it.
The one-running-job-per-lane index makes "check, then review" safe per pull request.

**Who may publish.** The review's authoritative records are `create_review`, `start_review`, the context stats, `create_run`,
`finish_run` (the result JSON), the `agent_findings` rows and `finish_review`. For a job, each is written in a transaction that
first runs `queue.verify_lease` (locks the job row, checks owner, fence and an unexpired lease). A worker whose lease expired, or
whose job was reclaimed, cannot write any of them, even if it keeps running. LLM-call and tool-call usage rows are not fenced: money
that was spent is always recorded.

**Stopping spend.** The cancel check (`claim.lost`, set by the heartbeat) runs before every LLM call and tool batch. A fenced write
that fails also sets it. So a lease-lost worker stops at its next step instead of finishing the investigation.

**Recovery.**

| Situation | Handling |
|---|---|
| Worker dies (lease expires) | `reap_expired`, holding the job row lock: the job's non-terminal reviews and runs become `FAILED / WORKER_LOST`, their findings are deleted (they were never authoritative), and the job is requeued (max 2 attempts) |
| A review was already published as terminal before the lease expired | never touched by the reaper (only `PENDING` / `RUNNING` rows) |
| Handler error after the review row exists | the handler settles its non-terminal reviews as `FAILED / INTERNAL_ERROR` (fenced), then the queue retries |
| A publication write fails quietly (the orchestrator's `_safe`) | after `run()` the handler checks the lease and the review row. Lease lost → `LeaseLost`, and the reaper settles it. Row not terminal → `FAILED / PUBLICATION_FAILED` |
| Orphans from an earlier job (its job no longer RUNNING) | settled as `FAILED / WORKER_LOST` by the next handler on that lane |
| Post-overlay enqueue fails (DB error, migration missing) | logged; the overlay job still SUCCEEDS. The sweep enqueues the review later |
| Provider misconfigured | `ConfigurationError` → job FAILED at once (no retry), repository health untouched, and `JOB_FAILED` stops automatic retries for that head |

**Sweep.** It runs in the review worker every `REVIEW_SWEEP_SECONDS` (300), only with `AUTO_REVIEW` on. It selects layers that
are READY and current, on ACTIVE repositories, whose `pr_states` row is open, not a draft and at the layer's head, that have been
READY for at least `REVIEW_SWEEP_GRACE_SECONDS` (120) and have no queued or running review job. It applies `review_decision` to each.
This is what keeps a PR whose post-overlay enqueue failed from missing its review permanently.

## 5. Configuration

| Variable | Default | Meaning |
|---|---|---|
| `AUTO_REVIEW` | off | `1/true/on/yes` enables automatic review jobs |
| `REVIEW_AGENTS` | `LOGIC` | comma-separated registry names |
| `REVIEW_ENQUEUE_DELAY_SECONDS` | 30 | delay before a queued review may start (absorbs bursts of pushes) |
| `REVIEW_MAX_ATTEMPTS_PER_HEAD` | 3 | automatic reviews per head, all outcomes |
| `REVIEW_JOB_MAX_ATTEMPTS` | 2 | queue attempts per review job (LLM spend is not idempotent) |
| `REVIEW_LEASE_SECONDS` | 120 | review worker's job lease (heartbeat every third) |
| `REVIEW_SWEEP_SECONDS` / `REVIEW_SWEEP_GRACE_SECONDS` | 300 / 120 | sweep period / minimum age of a layer before the sweep acts |
| `WORKER_KINDS` or `--kinds` | all but `AGENT_REVIEW` | job kinds a worker claims |
| `REVIEW_FREE_TIER_REPOS` | empty | GitHub repository ids (numbers) whose reviews may use a free provider tier (§6c). Public only |

Run two processes:

```bash
python -m app.indexing.worker                        # indexing: every kind except AGENT_REVIEW
python -m app.indexing.worker --kinds AGENT_REVIEW   # reviews: LLM provider configured here only
```

## 6. Stages 6 and 7: manual trigger, status and the PR page (2026-12-13, local only)

**API** (`app/routes/pull_requests.py`, service `app/agents/orchestration/manual.py`):

| Endpoint | Who | What |
|---|---|---|
| `GET /api/repositories/{id}/pulls/{n}/review-status` | anyone who may read the repository | active job (QUEUED / RUNNING, trigger, waiting for a layer), last finished job and its outcome, current pins (head, base generation, layer current, layer behind the PR head), latest review of the current head (`same_base`), `reviewed`, the automatic decision (`ATTEMPTS_EXHAUSTED`, `JOB_FAILED`, ...), `can_trigger` |
| `POST /api/repositories/{id}/pulls/{n}/reviews` body `{"rerun": bool}` | OWNER only (403 `FORBIDDEN` for a member, 404 for anyone else) | queues a MANUAL review job, or returns the job already queued or running (`deduplicated`) |

Errors are `{detail, code}`: `PR_CLOSED`, `UNTRACKED_BASE`, `ALREADY_REVIEWED` (with `review_id`; send `rerun` to review again),
`PR_NOT_FOUND`, `GITHUB_UNAVAILABLE` (503), `REVIEWS_UNAVAILABLE` (503, no 0018), `REVIEWS_MISCONFIGURED` (503).

**One job per pull request.** Every enqueue decision for lane `REVIEW:<n>` (automatic, sweep, manual, a manual job's own requeue)
takes a transaction-scoped advisory lock on (repository, PR) first (`jobs.lock_lane`). With the queue's one-QUEUED / one-RUNNING
rule this means:
* repeated clicks return the same job;
* a click that meets a queued automatic job turns it into the manual one (requester, `rerun`, starts now);
* an automatic trigger that meets a queued manual job leaves it unchanged;
* a click while a job runs returns that job and queues nothing.

**Older pull requests.** A PR without a `pr_states` row (opened before 0018) is verified on GitHub before anything is queued: an
installation token scoped to the one repository, `GET /repositories/{github_repo_id}/pulls/{n}` (`app/services/github_pulls.py`).
The answer must name this PR number and this repository's id. The state is then recorded as a webhook would, with
`last_action = manual_verify`. No transaction is held during the network call. If the layer is missing or behind the PR's head,
a PR_OVERLAY build is queued and the manual job waits for it.

**The MANUAL job** (`jobs.handle_agent_review`, trigger from the payload):
* At run time the requester must still be an OWNER with an unrevoked, fresh link (`authorize_repository`). Otherwise the job
  returns `REQUESTER_NOT_AUTHORIZED` and creates no review.
* The review runs through the requester's access with `trigger=MANUAL, user_id=requester`, so the user scope of the budget applies
  as well as the review and repository scopes. Automatic reviews still use system access and are not charged to a user.
* Manual reviews skip the automatic limits (drafts, `ATTEMPTS_EXHAUSTED`, `JOB_FAILED`): this is the recovery path. A closed PR is
  still refused, and a conclusive review of the same head needs `rerun`.
* When the layer is being rebuilt, or is behind the PR's head, the job queues itself again in 30 s (`WAITING_FOR_LAYER`), at most
  10 times, then gives up with `LAYER_NOT_CURRENT`.
* The worker stores the handler's outcome code in the finished job's payload (`outcome`), so the page can say why a job did not
  review.
* Lease fencing, `FencedReviewStore`, cancellation and the reaper are unchanged.

**Findings are results only when final** (`app/agents/usage/reports.py`). A finding is listed, counted (repository findings, the
dashboard's counts) or shown in a review only when its review is COMPLETED, INCOMPLETE, BUDGET_EXHAUSTED or FAILED, and was not
abandoned (`WORKER_LOST`, `LEASE_LOST`, `PUBLICATION_FAILED`). Reviews carry `findings_final`. For a review that is not final:
* run findings are `[]`;
* run finding counts are null;
* the findings in each run's result JSON are removed from the response.

**Frontend** (existing pages reused):
* The "AI reviews of this pull request" card gets a button in its header (`components/pullRequests/ReviewControl.jsx`):
  * owners see "Run review", "Run again" once the current commit has a finished review, or "Retry review" after a failed job;
  * the button shows "Starting…" during the request;
  * while a job exists the button is replaced by "Review queued…", "Waiting for the analysis to update…" or "Review running…";
  * members see the job state without the button.
* Notices say:
  * why a request was refused;
  * that the last job failed (with its error);
  * why a manual job did not review;
  * that automatic reviews stopped (`ATTEMPTS_EXHAUSTED`, `JOB_FAILED`).
* Polling and refresh:
  * the status is polled every 3 s while a job exists and every 15 s otherwise;
  * when the job changes, the review list and the findings are refetched, so new results appear without a reload.
* Each review in the list is labelled against the page's layer:
  * `current` (same head, same MAIN generation);
  * `older base` (same head, earlier generation);
  * `older commit`.
* Findings of an unfinished review are not counted.
* The review page says when a review is still running, or did not finish, and shows no findings for it.
* With an older backend that has no status endpoint, nothing new is shown.

## 6a. Remaining stages

* **Stage 8, live validation.** Manual reviews of real pull requests from the PR page (first: CityMatch #3 and #4, triggered by the
  project owner), with `AUTO_REVIEW` off. Migration 0018 is on Supabase (2026-12-13).

## 6b. OWNER role from GitHub's ownership record (2026-12-13)

Before this change no code path ever wrote `OWNER`: every link was `MEMBER` (all 8 links on Supabase), so the Stage 6 button could
not appear. The tests had seeded `OWNER` directly.

* **Evidence.** A link gets `OWNER` only when GitHub's own record of the repository (`owner.id` in the installation's repository
  listing) equals the user's GitHub id. Logins and names are never evidence. `freshness.role_for`: owner seen → `OWNER`, another
  owner seen → `MEMBER`, not seen → keep the stored role. Nobody is promoted without that record.
* **Where it is applied.** Clone / refresh registration (`routes/repositories._register`, from the listing it already fetched),
  read-time re-verification (`ensure_fresh`, after `AUTH_TTL`) and sign-in (`reconcile_user`). Only a conclusive ALLOWED check
  changes a role; DENIED revokes as before and INCONCLUSIVE changes nothing. A change is audited (`access_events.ROLE_CHANGED`).
* **Existing links** are upgraded at their next re-verification (the first read after `AUTH_TTL`, 15 min, or the next sign-in).
* **Not covered.** Collaborators with admin rights on someone else's repository: the app's installation credentials do not show a
  user's permissions, and the access model (D-1: the installation belongs to the user) does not link them anyway.
* Read access is unchanged: it still depends only on an active, fresh link.

## 6c. Free provider tier for opted-in public repositories (2026-12-13)

The Gemini free tier lets Google use prompts. It stays refused by the provider factory unless the caller passes
`allow_free_tier=True`, which only the synthetic evaluation and the review job handler do. The handler passes it only when the
provider comes from the environment (the review worker) and `jobs.free_tier_refusal` finds, per job:

1. the repository's GitHub id listed in `REVIEW_FREE_TIER_REPOS` (explicit, per repository);
2. stored visibility exactly `public`;
3. GitHub, asked at that moment with a token scoped to the repository (`GET /repositories/{id}/pulls/{n}`), reporting the PR's base
   repository as this one with `private: false`.

Anything else, including GitHub being unreachable or not stating visibility, refuses: the job ends with outcome
`FREE_TIER_REFUSED` before any provider is built, and the PR page explains it. A paid provider never consults this gate. Budget,
call, token and retry limits are unchanged (with `GEMINI_BILLING=free` the cost limits price Gemini at $0, so token and call
limits are the binding ones).

**What is sent.** The Logic Agent's system prompt and tool descriptions (PatchProof's own text), and repository content the tools
serve: only indexed files of the PR and base layers. Dotfiles (such as `.env`) are never indexed. PatchProof's credentials are
never in a prompt: the Gemini key is sent only as the request's authentication header. There is no redaction of secrets hardcoded
in indexed source files; a scan of CityMatch PR #3 and #4 heads (2026-12-13) found only placeholders in the README.

## 7. Implementation results (2026-12-13, local only)

**Database.** Migration 0018 was applied to the local `patchproof_test` database only (upgrade, downgrade, upgrade: clean).
Supabase is still at 0017. Code written for 0018 runs safely against a 0017 database:
* the webhook skips `pr_states` when the table is missing;
* `AUTO_REVIEW` is off by default;
* the default worker does not claim `AGENT_REVIEW`;
* the ORM models do not map the new columns.

**Tests** (all LLM turns scripted; no paid calls):

| Suite | Result |
|---|---|
| `tests/unit/agents/test_review_job_units.py` (new) | 9 passed: metered and orchestrator cancel, settings, worker kinds |
| `tests/integration/agents/test_review_jobs.py` (new) | 12 passed: handler, policy, fencing, reaper, worker, enqueue, sweep |
| `tests/integration/indexing/test_review_trigger.py` (new) | 6 passed: overlay trigger, close cancels, webhook PR state |
| Baseline before changes (agents, queue, S6 handlers, abandoned scans, migration chain) | 209 passed |
| Strict full suite `scripts/full_suite.sh` (`--require-db`, no skips allowed) | **1,900 passed, 0 skipped** (12 min 24 s) |

**Mutation checks** (each change was made temporarily, then reverted):
* Removing the lease check from `FencedReviewStore.publish` makes the lost-lease publication test fail.
* Removing the cancel check from `MeteredProvider`, or the review settlement from `reap_expired`, makes 4 tests fail.

### Stages 6-7 results (2026-12-13, local only)

| Suite | Result |
|---|---|
| `tests/integration/agents/test_manual_reviews.py` (new) | 12 passed: OWNER-only API, one job for repeated / concurrent / auto+manual requests, GitHub verification (mocked), rerun, recovery after `ATTEMPTS_EXHAUSTED`, drafts, requester re-check, waiting for a layer, user budget, findings visibility, worker outcome |
| Strict full backend suite `scripts/full_suite.sh` | **1,912 passed, 0 skipped** (12 min 13 s) |
| Frontend `npm test` (Vitest) | 143 passed (17 files), including 5 new review-control tests and 2 new review-page tests |
| Frontend `npm run lint`, `npm run build` | clean |

**Mutation checks** (each change was made temporarily, then reverted):
* Letting an automatic enqueue overwrite a queued manual job makes the concurrency test fail.
* Removing the final-review filter from the findings list makes the findings visibility test fail.

### OWNER roles and free tier results (2026-12-13)

| Suite | Result |
|---|---|
| `test_s7_authorization.py` (9 new tests) and `test_github_identity.py` (1 new test) | OWNER only from GitHub's owner id; upgrade, downgrade and keep; no change without a conclusive ALLOWED check; clone registration |
| `test_review_jobs.py` (5 new tests) | refusal for not opted in, stored or live private, unknown visibility, another repository, GitHub down; allowed path passes `allow_free_tier=True`; paid provider skips the gate |
| Relevant suites (agents, review trigger, authorization, identity, clone pipeline) | 307 passed |
| Strict full backend suite | **1,927 passed, 0 skipped** (11 min 52 s) |
| Frontend tests / lint / build | 143 passed / clean / built |

**Mutation checks** (reverted): skipping GitHub's live `private` check fails the refusal test; making `role_for` always OWNER fails 3 role tests.

## 8. Known limitations

* **Partial-run findings under one review.** Each run's findings are their own fenced transaction, published as soon as that run
  ends. If the lease is lost between one agent's findings and `finish_review`, those findings exist until the reaper settles the
  review and deletes them. With one agent this window is a few milliseconds; with several agents it is one agent's duration.
  Since Stage 7 the API never shows them: findings of a review that is not final, or was abandoned, are filtered out. The rows
  still exist in the database until the reaper settles the review.
* **Base churn.** A busy MAIN can make several reviews of the same head stop with `STALE_SNAPSHOT`. They are capped at
  `REVIEW_MAX_ATTEMPTS_PER_HEAD`, after which the head is not reviewed automatically (`ATTEMPTS_EXHAUSTED`).
* **Pre-0018 pull requests.** PRs with no `pr_states` row are skipped by the automatic path (`PR_STATE_UNKNOWN`) until their next
  webhook delivery. An owner can review one manually: its state is verified on GitHub first (Stage 6).
* **Requester freshness in the worker.** A manual job checks the requester's link in the database only: the worker does not renew
  links over the network. A job that waits longer than `AUTH_MAX_STALE` after the link was last verified ends as
  `REQUESTER_NOT_AUTHORIZED`; the owner opens the page (which renews the link) and asks again.
* **Reruns are limited by budget only.** "Run again" has no rate limit of its own. The user, repository and review limits bound
  the spend.
* **Waiting for a layer.** A manual job waits at most 10 x 30 s for a layer rebuild, then gives up (`LAYER_NOT_CURRENT`, shown on
  the page).
* **Automatic decision before the lock.** The post-overlay trigger evaluates the policy before it takes the lane lock. If a manual
  review finishes in between, one extra automatic job is queued. It then returns `ALREADY_REVIEWED` without calling the provider
  (the handler checks the policy again).
* **CSRF.** The POST relies on the existing protections: a SameSite=Lax session cookie and the CORS allowlist. There is no CSRF
  token, as for the other POST endpoints.
* **Polling.** An open PR page asks for the review status every 15 s (3 s while a job exists). There is no push channel.
* **Noisy logs on lease loss.** Refused publication writes are logged by the orchestrator's `_safe` as errors with a traceback.
* **Crashed reservations.** Budget reservations left by a crashed worker stay counted until the usage window ends
  (existing behaviour, 0016).
* **Hardcoded secrets.** Secrets committed inside indexed source files would reach the provider; there is no redaction step.
  Dotfiles are excluded from indexing.
* **Free-tier visibility check costs one GitHub call per review job** (fail closed when GitHub is slow or down).
* **OWNER upgrade timing.** An existing link becomes `OWNER` only at its next re-verification (up to `AUTH_TTL` after the last).
* **Real-provider latency.** The review lease (120 s, heartbeat every 40 s) has not been exercised against a real provider's
  latency (Stage 8).
