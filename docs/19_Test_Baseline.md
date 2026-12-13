# Test baseline (milestone M0)

Date: 2026-12-05 · Branch `feature/schema-v2` · Python 3.13.0 · PostgreSQL 17.7 (Homebrew, local) · Node/Vitest as in `frontend/package-lock.json`.

## How to reproduce

```bash
cd backend
pip install -r requirements.txt -c requirements.lock.txt      # exact versions; nothing was upgraded to pin them
export DATABASE_URL_TEST="postgresql+psycopg://<local-role>@localhost:5432/patchproof_test"
export DB_SSLMODE=disable                                     # local PostgreSQL has no TLS; not needed for Supabase
DATABASE_URL="$DATABASE_URL_TEST" alembic upgrade head        # schema must be at head (0012)
scripts/full_suite.sh                                         # STRICT full run (~7 minutes), see below
python -m pytest tests/unit -q                                # unit tests alone: no database, no flag needed

cd ../frontend && npm ci && npm run lint && npm test
```

### Strict mode

`scripts/full_suite.sh` (equivalent to `python -m pytest --require-db`, implemented in `tests/conftest.py`):

* refuses to start unless `DATABASE_URL_TEST` is set **and** its host is `localhost`, `127.0.0.1` or `::1`;
* fails the run (exit code 1) if **any** test is skipped, for any reason.

A plain `pytest` is unchanged: without `DATABASE_URL_TEST` the 598 integration tests skip silently and the exit code is 0.
Use the strict command for every claim of "full suite passes". Checked on 2026-12-05: no variable, non-local host and a
skipped test each fail the strict run; the same cases pass or skip as before without the flag; `tests/unit` still runs alone (626 passed).

Never point `DATABASE_URL_TEST` at Supabase or any database you care about: the integration tests write (they delete only the repositories they create).
Without `DATABASE_URL_TEST` the 598 integration tests are **skipped, not failed**, so a green run without it proves much less.

## Result

| Category | Tests | Needs DB | Result |
|---|---|---|---|
| `tests/unit` (resolution 238, extractors 147, web 84, sql 66, retrieval 54, cross 24, other 13) | 626 | no | all pass |
| `tests/integration` (pipelines, incremental equals full, schema v2) | 323 | yes | all pass |
| `tests/integration/retrieval` | 275 | yes | all pass |
| `tests/benchmarks/resolution` (Tier A gates, Tier B tooling) | 85 | no | all pass |
| `tests/benchmarks/web_sql` | 13 | no | all pass |
| **Backend total** | **1,322** | | **1,322 passed, 0 failed, 0 skipped** (412 s) |
| Frontend (Vitest, 9 files) | 78 | no | all pass |

`tests/mutation` and `tests/perf` are scripts, not collected tests; they are run by hand (see docs 15 and 18).
One warning: Starlette deprecates `httpx` in `starlette.testclient` (`httpx2` suggested). Harmless today; revisit when upgrading Starlette.

### Fresh-environment verification

A new virtual environment was built with `pip install -r requirements.txt -c requirements.lock.txt` (PyPI, Python 3.13.0).
It contains exactly the 41 locked packages plus `pip`, `pip check` is clean, and the strict full suite run in it gave
**1,322 passed, 0 failed, 0 skipped (407 s)**, the same as in the original environment.

## Known anomaly: Vitest discovery (not investigated)

One frontend run, made while the backend suite was running on the same machine, reported `Test Files 3 passed (3)` and
`Tests 14 passed (14)` instead of 9 files and 78 tests. No test failed. It did not recur in the 3 runs made straight afterwards (all 9 files, 78 tests),
all under the same load, nor in the earlier idle runs. Cause unknown; the working hypothesis is a transient problem in file discovery or worker
start-up under CPU contention. Not investigated further by decision. **If it recurs:** record the full Vitest output,
the machine load and `npx vitest list`, and compare the file count with `find frontend/src -name '*.test.*'` (9 files).

## Dependency pinning

* `requirements.txt` pins every direct dependency to the version already installed when the suite passed; `requirements.lock.txt` pins the 41-package transitive closure. `pip check` reports no conflicts and `pip install --dry-run --no-index -r requirements.txt -c requirements.lock.txt` reports everything already satisfied.
* Two additions, not upgrades: `psycopg[binary]` (the tests and the documented local URL use psycopg 3, which the old file did not list) and `pydantic` (imported directly, previously only transitive).
* The tree-sitter grammars are the pins that matter most: a grammar change alters extracted facts. Example: tree-sitter-javascript 0.25.0 rejects a bare `&` or `&&` in JSX text (the cause of the PARTIAL `InfoForm.jsx`).
* The frontend was already pinned by `package-lock.json`.

## Repository hygiene done in M0

| File | Purpose found | Action |
|---|---|---|
| `backend/has_error:` | empty, tracked since the R2 commit, evidently a shell-redirect accident; no references | deleted |
| `backend/test_mapper.py` | dry-run of parse + mapping with a hard-coded `workspaces/.../CityMatch` path; superseded by `dry_run_parse.py`; pytest-style name but no tests | deleted (recoverable from git history) |
| `backend/dry_run_parse.py` | the same dry run, taking a path argument; useful | moved to `scripts/`, docstring added |
| `backend/test_github_app.py` | manual smoke test of the GitHub App credentials (live GitHub API, never prints the token) | moved to `scripts/github_app_smoke.py`, docstring added |
| `pytest.ini` (new) | `testpaths = tests` so root-level scripts are never imported during collection | added |

Left in place on purpose, see "Remaining concerns" in the M0 report: `app/services/test_detection.py` (production module with a test-like name), `app/services/parser/test_advanced.py` and the `sample.*` files (sample inputs, not tests), `project_structure.txt` (stale tree listing).


## After M2 S0-S4

Strict backend suite: **1,460 passed, 0 skipped** on `patchproof_test` (isolation off and on) and on the hardened simulation database as `pp_owner` (schema 0010). Randomized differential run: 100 seeds x 10 steps, 243 tests in `tests/integration/indexing` passed. Frontend: 78 Vitest tests, eslint clean. See `docs/24_M2_S0_S4_Implementation_Report.md`.

## M2 S5/S6 update (2026-12-05)

Strict backend suite: **1,538 passed, 0 skipped** on the hardened non-superuser simulation database (schema 0012) and 1,527 + the one
updated test (`test_load_layer_refuses_foreign_snapshots_and_reads_a_pr_layer_through_effective_files`) on `patchproof_test`.
New: S5 43 tests (15 propagation, 13 semantic hashing, 15 DB), S6 32 tests (22 overlay, 10 handlers/webhooks/git).
`alembic check` clean, permission audit 0 problems (local hardened DB and live Supabase at 0012).

Strict backend suite after the review-job integration (docs/33, migration 0018 on `patchproof_test` only): **1,900 passed, 0 skipped** (2026-12-13).
1,912 passed, 0 skipped (2026-12-13, after review job Stages 6-7); frontend 143 passed.
* 1,927 passed, 0 skipped, 7 subtests passed (2026-12-13, after OWNER roles and the free-tier gate, docs/33 §6b-6c); frontend 143 passed.
* 1,995 passed, 0 skipped, 42 subtests passed (2026-12-13, after Logic Agent V4 (docs/34) and merging the teammate's PR-intent and Security Agent branches (docs/35)); frontend 151 passed, lint clean.
