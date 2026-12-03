# Step 2B, Phase A: live validation of the retrieval layer against Supabase

Method: `backend/scripts/live_retrieval_check.py`, run against the database named by `DATABASE_URL`
(Supabase). Every statement ran in a `REPEATABLE READ, READ ONLY` transaction that was rolled back. No sessions
were created, no scan was run, no data was written. The destructive, mutation, benchmark and full integration
suites were not run against Supabase.

## Results (4 repositories in scope; all checks passed)

| Check | Result |
|---|---|
| Server / migration head | PostgreSQL 17.11; `alembic_version` = `0005` = the code's only head |
| Required columns, `PARTIAL` in `files_parse_status_check`, `pg_trgm` | present |
| Summary counts vs independent SQL counts (files, symbols, calls, imports) | equal for every repository |
| Snapshot commit, scan history length, parse-problem counts | equal to stored rows |
| Tree root file counts, outline vs file `symbol_count`, raw-call labelling, symbol search by name | consistent |
| Source (file range and symbol) at the indexed commit | `VERIFIED`, commit equals snapshot commit |
| Snapshot source probe (`check_source=true`) | available for all four |
| Authorization (service level): unlinked user, unknown id, non-integer id | `NotFound` / `InvalidArgument` |

Repositories and figures (files / symbols / calls / imports): CityMatch 30 / 46 / 376 / 82 (1 FAILED file, all calls
`PENDING`), ClubActivityManager 2 / 46 / 413 / 30, ShapesDemo 3 / 17 / 16 / 5. Two repository rows are named
CityMatch (GitHub ids `-1` and `1157658093`); they share one clone path. This is existing data and was not changed.

Not checked live: HTTP-level 401/404 behaviour (needs a login session; creating one writes to Supabase). It is
covered by the local integration suite and will be exercised in the browser with the user's own session.

## Differences between local PostgreSQL and Supabase

- Latency: `summary` takes about 750 ms on Supabase against about 100 ms locally (10 statements over a pooled
  connection, network round trips). Every other measured call is a few statements; budget about 70 ms per statement.
- Collation: Supabase `en_US.UTF-8`, local test database `en_IN`. Ordering of mixed-case and punctuation names is
  collation-dependent (documented in R2/R3); tests do not depend on it except where noted.
- The connection is a Supabase pooler on port 5432 with `sslmode=require`; local uses `DB_SSLMODE=disable`.
  `SET LOCAL statement_timeout` and `REPEATABLE READ, READ ONLY` worked through the pooler.
- Extensions: Supabase also has `vector`, `supabase_vault`, `pg_stat_statements`; retrieval uses only `pg_trgm`.

## Legacy snapshot pinning

All four indexed commits were present in their local clones but unpinned (indexed before pinning existed).
`backend/scripts/backfill_pins.py` (dry run by default, `--apply` writes one git ref per clone, reads the database
read-only) was applied: the four commits are now pinned under `refs/patchproof/indexed/`. Nothing in the database
changed. Any clone created on another machine needs the script run there; new scans pin automatically.
