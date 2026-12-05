# 21. M1 security and correctness closure

Read-only against live (counts and catalog queries only). Nothing was applied to Supabase, nothing was pushed, M2 was
not started. Evidence labels: **confirmed** = reproduced or proven from the code; **theoretical** = needs conditions
this review could not produce or that depend on GitHub behaviour not exercised here.

## 1. The seven authorization concerns (docs/20, section 6)

| # | Concern | Status | Severity | Fix before M2? |
|---|---|---|---|---|
| 1 | Access is never revalidated against GitHub | confirmed (code) | High for private repositories | Design now, implement with the webhook work |
| 2 | Installations matched by login string, not account id | confirmed weakness; exploit theoretical | Medium (impact high, likelihood very low) | Yes: one-line, low risk |
| 3 | `upsert_repository` overwrites from whichever user clones | confirmed behaviour; exploit theoretical | Low | No (resolved by #1) |
| 4 | Organization installations are never matched | confirmed; functional gap, not exploitable | Low | No |
| 5 | CORS hardcoded to `localhost:5173` | confirmed; configuration limit, not a vulnerability | Low | No (before any non-local deployment) |
| 6 | `oauth_states` is an in-memory set | confirmed: unbounded growth (measured) and multi-worker failure; CSRF protection itself intact | Low to Medium | Before any exposed deployment |
| 7 | Session cookie `secure` only if `COOKIE_SECURE=true` | confirmed insecure default | Medium in production, none locally | Before any non-local deployment |

### 1. Stale access (confirmed)
* **Paths:** `app/retrieval/access.py::authorize_repository` (the only check on every retrieval route, and `/status`)
  consults only `user_repositories`. `repo_registry.link_user` only inserts. Nothing in `app/` deletes a row, and no
  retrieval route calls GitHub. Source is read from the server's local clone (`git_source.py`).
* **Prerequisite:** the user once had genuine access (collaborator removed, repository transferred, App uninstalled or
  narrowed, repository made private to fewer people).
* **Consequence:** that user keeps reading symbols, scans and **source code** of a private repository indefinitely.
* **Fix:** (a) revalidate on a short TTL and on login, deleting links GitHub no longer supports; (b) handle the
  `installation`, `installation_repositories`, `repository` (transferred, privatized) and `member` webhook events, which
  the Step 5 receiver needs anyway; (c) until then, a manual revoke script. GitHub-side verification should use a
  user-level view of access (`GET /user/installations`, user-to-server token) rather than the App's own list, which also
  fixes #2 and #4; the cost is holding a user token, which the code deliberately does not do today.
* **Not exercised:** real GitHub behaviour (needs live credentials).

### 2. Login-string matching (confirmed weakness, theoretical exploit)
* **Paths:** `github_app.py::get_user_installation_repositories` filters `installation.account.login == user.github_username`;
  `session_store.upsert_user` refreshes the stored login only at login; sessions last 24 h.
* **Prerequisite:** user A renames their GitHub account while holding a live session; another person claims the old
  login and installs the App; A's session then lists and can clone that person's repositories.
* **Consequence:** cross-user exposure of the other person's private repositories to A (high impact), in a window of at
  most 24 h that needs GitHub to release and reuse the login.
* **Fix:** match `installation.account.id == user.github_id` and `account.type == "User"`. Costs nothing.

### 3. Overwriting on upsert (confirmed behaviour, theoretical exploit)
* **Paths:** `repo_registry.upsert_repository` sets `installation_id`, `clone_url`, `visibility`, `default_branch` from the
  caller's GitHub payload. A repository appears in one installation at a time, so concurrent conflict needs a transfer.
* **Consequence:** after a transfer the new owner's clone rewrites the row while the old owner keeps their link (#1).
  Otherwise a wrong `installation_id` makes token creation fail (a 502), not a leak.
* **Fix:** resolved by #1 (remove stale links); keep the upsert.

### 4. Organization installations (confirmed, functional)
`account.login` of an organization never equals a user's login, so organization repositories cannot be onboarded.
No exposure. Fix with #1/#2 (user-level installation listing). Also: `/app/installations` is read with
`per_page=100` and no paging, so installations beyond the first 100 are invisible.

### 5. CORS (confirmed, configuration)
`allow_origins=["http://localhost:5173"]` breaks any other deployment. Do not "fix" it with `"*"` plus credentials:
verified with this Starlette version, that setup answers any `Origin` (here `https://evil.example`) with
`Access-Control-Allow-Origin` set to that origin and `Access-Control-Allow-Credentials: true`, on simple and preflight
requests alike, which would let any site read authenticated responses. Use an `ALLOWED_ORIGINS` environment list.
CSRF is not what CORS protects here; the session cookie is `SameSite=Lax`, which blocks cross-site POSTs.

### 6. In-memory OAuth states (confirmed)
Measured: 5,000 unauthenticated `GET /api/auth/github/login` calls left 5,000 stored states (about 84 bytes each,
about 84 MB per million requests) because only the callback ever removes one. Also: with more than one worker, or after a
restart, a callback can miss its state and the login fails. The CSRF check (cookie equals query, one-time use) works.
**Fix:** stateless signed state (HMAC of nonce and timestamp, verified with the cookie, short expiry) and a rate limit.

### 7. Cookie `Secure` default (confirmed)
`secure=os.getenv("COOKIE_SECURE","false")=="true"` fails open. In production without the variable, the session cookie
(24 h, grants everything the user can read) is also sent over plain HTTP. **Fix:** default to Secure; allow an opt-out
only when `FRONTEND_URL` is `http://localhost…`; refuse to start with an `https` frontend and an insecure cookie.

## 2. Strict suite on the hardened simulation database

Intended role `pp_owner` (non-superuser, owns the objects, BYPASSRLS), proposed 0008 applied, run with `--require-db`
(any skip fails the run): **1,345 passed, 0 failed, 0 skipped** (303 s), on the tree after all closure changes. The same
suite on `patchproof_test` as the local role: **1,345 passed, 0 failed, 0 skipped** (304 s). Earlier run at commit
`0c32756`, before the closure fixes: 1,339 passed. The 6 added tests are the masking review tests.

## 3. `symbol_embeddings` (read-only investigation of live)

* **Origin:** migration `0003_symbol_embeddings.py` (commit `7c5ddbf`, 2026-12-03). It creates the table only if the server
  offers pgvector and otherwise skips itself. Local PostgreSQL has no pgvector (`pg_available_extensions` shows none),
  Supabase does, so the difference is expected, and `migrations/env.py` already excludes it (`_NOT_IN_MODELS`).
* **Purpose:** a future embedding cache keyed by `(repo_id, body_hash, model)` so unchanged function bodies keep their
  vector across rescans and snapshot layers. Dimension 1536 is a placeholder until a model is chosen.
* **State:** `vector` extension 0.8.2 in `public`; columns `repo_id uuid`, `body_hash varchar(64)`, `model varchar(100)`,
  `embedding vector(1536)`, `created_at`; primary key plus a `ON DELETE CASCADE` foreign key to `repositories`; no vector
  index (documented as deferred until data exists). **0 rows**, 16 kB, no inserts or updates ever recorded.
* **Dependencies:** no views, triggers or functions reference it; nothing in `app/` touches it. RLS is on; privileges only
  for `postgres` and `service_role`.
* **Conclusion:** intentional, empty, unused; not a defect. Consequences: tests cannot cover it locally, and any later
  migration that touches it must be conditional on pgvector. Not modified.

## 4. Review of the masked-source retry

| Requirement | Result |
|---|---|
| Linear time | **Defect found and fixed.** `_JSX_TEXT_RUN` (`>([^<>{}]*&[^<>{}]*)<`) was quadratic when no `<` followed: 4.1 s at 40 KB and 16.4 s at 80 KB. My earlier hostile test only covered inputs that matched, so the "linear" claim in docs/20 was wrong. Now `>([^<>{}]*)(?=<)` with the `&` found inside the run; regression tests cover failing and matching shapes. The variance scan was already bounded. |
| Original offsets, Unicode | Holds: masking replaces ASCII bytes with spaces on bytes (UTF-8 continuation bytes are never `&`, `in`, `out`, `<`, `,`), so length and every offset are unchanged. New test compares a file with CJK/emoji before the annotations against the same file with annotations replaced by same-length spaces: symbols, lines and call byte columns are identical. |
| Not masking strings, comments or unrelated syntax | **Weakness found and fixed.** The finders also matched text inside comments and strings, and `f(a, in x)` looks like a variance modifier. A masked parse is now accepted only if every blanked byte sits directly in the construct it is meant for (`type_parameters` for variance, `jsx_text` for ampersands); other spans are dropped and the copy re-parsed once. |
| Genuine errors stay detectable | **Defect found and fixed.** Before: `f(a, in x)`, `foo(a, out b)` and `[a, in b]` were reported as clean. Now they keep their syntax error. Real repositories are unchanged: zod 517 TypeScript and 6 JavaScript files parse, axios 251 JavaScript and 30 TypeScript, gson 271 Java; the only errors are the same unrelated CSS and HTML files. |
| Source retrieval returns the original | Holds, with one leak fixed. Retrieval reads `git cat-file blob` and checks the blob SHA-1; content hashes come from `path.read_bytes()`. Checked on zod `v4/core/schemas.ts`: integrity VERIFIED, equal to the file on disk, still contains `<out `. **Leak fixed:** `_module_doc` read `node.text` from the masked tree, so a leading doc comment could be stored with blanked characters (reproduced: `a > b & c < d` was stored as `a > b   c < d`). It now reads the original bytes. |

Parser versions for javascript and typescript are bumped 5 to 6, so stored rows are re-extracted.

### Additional finding (pre-existing, not part of the masking): extraction time on error trees
Extraction of a file whose syntax-error recovery produces a flat tree is quadratic. Measured on a small crafted file
(`>` followed by `x&` repeated): 4 KB 0.06 s, 16 KB 0.81 s, 64 KB 12.6 s (4x per doubling, two test suites running at the
time). The cause is tree-sitter's `node.parent` on such trees (all nodes: 37 s at 96k nodes); the extractor calls it in
`_record_load` and about 20 other places. A valid file of the same size is linear (0.12 s at 64 KB). The 5 MB file cap does
not bound it (extrapolated, not measured: hours). Python and Java extractors were not measured. This is an availability
defect reachable by anyone who can put a file into a repository that gets indexed, and ingestion runs in the API process.
It is not caused by the retry. **Recommendation:** a per-file time or node budget (skip deep extraction and report a parse
error when exceeded), and run the scan in a worker with a deadline, before any automatic (webhook- or PR-triggered)
indexing is enabled.

## 5. Review of the proposed hardening migration (`migrations/proposed/0008_permission_hardening.py`)

**Existing objects.** Revokes all privileges from PUBLIC, `anon` and `authenticated` on non-extension functions and on
every table, view, materialized view and sequence in `public`; enables RLS on every table, `alembic_version` included.
Verified: audit 26 problems before, 0 after (simulation); restricted-role probes denied; a new table and a new function
are denied; Alembic still works with RLS on `alembic_version` (`alembic current` as `pp_owner`: 0007).

**Future default privileges.** Changes only the default ACLs of the role that runs it (`postgres`). Live facts: both
`postgres` and `supabase_admin` have default ACLs in `public` granting `anon`, `authenticated` and `service_role`
everything. **0008 cannot change `supabase_admin`'s**, so anything that role creates in `public` (extension installs) is
still born with those grants. That is outside our control, is not an application table, and the audit now prints it as
INFO. RLS on future tables is still a per-migration obligation (no policy is added by default); the audit's R check
catches a miss.

**Backend roles.** The backend connects as `postgres` (not superuser, BYPASSRLS, owner of all six functions and all
tables in `public`); unaffected, shown by the strict suite as the equivalent `pp_owner`. `service_role` is untouched
(it is Supabase's master key; keep it out of any client). A future least-privilege application role would need explicit
grants plus BYPASSRLS or policies, since RLS is deny-all. Not required now.

**Supabase-managed objects.** Only `public` is touched. The 149 extension-owned functions in `public` (pgvector, pg_trgm,
owned by `supabase_admin`) are skipped and stay PUBLIC-executable, as is normal for extension support functions.
Other schemas (`auth`, `storage`, `realtime`, `vault`, `graphql*`, `extensions`) are untouched. All 18 `public` tables are
owned by `postgres`, so `ENABLE ROW LEVEL SECURITY` will not fail on ownership.

**Compatibility notes.**
* The global `ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC` applies to everything `postgres` creates in
  any schema from then on, and the schema-level revokes drop the Supabase-style explicit grants for `anon` and
  `authenticated` in `public`. A function intended as a public RPC would need an explicit `GRANT`. The application does
  not use PostgREST or `supabase-js` (no reference in the frontend).
* `anon` and `authenticated` keep `USAGE` on schema `public`; that is harmless with no table or function privileges.
  The stronger control is to remove `public` from the Data API's exposed schemas (or disable the Data API) in the
  Supabase dashboard. That setting is not visible from SQL here and was **not verified**; check it in the dashboard.
* On plain PostgreSQL (CI, local) the API-role steps are skipped; RLS is enabled and the global default revoke still runs.
* Idempotent (applied twice in the simulation); the downgrade is a deliberate no-op.
* Applying it to live needs your explicit approval, a read-only audit immediately before and after, and a role that owns
  the objects. It runs inside Alembic's transactional DDL, so a failure rolls back.

## 6. Migration numbering

Verified with a scratch copy of `versions/` (Alembic `ScriptDirectory`):

| Case | Result |
|---|---|
| A later migration declares `down_revision = "0008"` while hardening stays in `proposed/` | `KeyError '0008'`: the chain breaks |
| Hardening adopted into `versions/` as 0008, next migration is 0009 | one head, `0009` |
| Another file also declares revision 0008 | the two shadow each other (two heads reported, a silent mix-up) |

**Recommendation:** adopt the hardening file as the real `0008` in `versions/` **before** any Step 5 migration is written
(its content is already tested), reserve `0009` onward for incremental indexing, and keep the live database at 0007 until
you approve applying 0008. `alembic upgrade head` would then include it, so any environment upgrade is the explicit
step; the tests do not run migrations themselves (`tests/integration/conftest.py` expects the database to be upgraded
beforehand). Every Step 5 migration should enable RLS on its tables, and the permission audit should become a test on
the local database, so a new table born open fails the suite. Until you decide, nothing is moved.

## 7. Must any confirmed defect be fixed before M2?

None of these makes the current local code unsafe to start M2. Recommended order, your decision:

1. **Hostile-file extraction stall (section 4):** before any automatic indexing is enabled; M2 adds that.
2. **#1 stale access and #2 login matching:** #2 now (trivial); #1 designed now and implemented with the webhook handlers.
3. **#6 and #7:** before any non-local deployment.
4. #3, #4, #5: deferrable.

Already fixed in this closure: the masking defects in section 4 (quadratic regex, hidden syntax errors, masked docstring).

## 8. Final test counts

1,345 = 644 unit + 323 integration + 280 integration/retrieval (including the 5 authorization-matrix tests) + 85 benchmarks/resolution + 13 benchmarks/web_sql. Frontend untouched (78 tests, last run in M0).
