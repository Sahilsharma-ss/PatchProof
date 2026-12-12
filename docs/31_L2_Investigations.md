# L2 investigations: source on other machines, and retrieval round trips

Status: findings and proposals. Only item B1 (grouping one turn's tool calls into one pinned read) is implemented, in the agent
layer, because it changes no retrieval code. Everything else waits for approval.

## A. `SOURCE_UNAVAILABLE (CLONE_MISSING)` for repositories indexed on another machine

### What happens

Source is never stored in the database. `app/retrieval/git_source.py` reads it from the repository's local Git clone
(`WORKSPACE_ROOT/<owner>/<name>`), by blob id (content-addressed, exact) and falls back to `commit:path`. The database is shared
by the team, but each clone lives only on the machine that ran the scan. A machine that did not index the repository has rows
for it but no Git objects, so every source read reports `CLONE_MISSING`. This is the designed behaviour (never serve other
content), not a bug, but it makes reviews from any other machine (or a second server) blind to code.

Observed: `Sahilsharma-ss/PatchProof` PR #3 (indexed elsewhere) gives `CLONE_MISSING` for every symbol here, while Jim Corbett
PR #1 and CityMatch PR #3 (indexed here) read source normally.

### Requirements

* Commit-pinned: a review must read exactly the indexed bytes (the stored `git_blob_sha`), never "whatever the branch has now".
* Secure: GitHub credentials stay short-lived installation tokens, never stored, never in URLs or logs; only repositories the
  installation can read.
* Scalable: no full copy of every repository per machine up front, no source duplicated into Postgres.
* No silent fallback: if bytes cannot be verified, say so (as today).

### Options considered

| Option | Pinned | Duplication | Cost | Verdict |
|---|---|---|---|---|
| 1. Store file contents in Postgres | yes | full copy per snapshot (large, grows with every scan and PR layer) | DB size, slower scans | rejected: duplicates the repository in the database |
| 2. Ask the user to clone on every machine | yes | full clone per machine | manual, fragile | rejected |
| 3. GitHub Contents API by `path@commit` | yes (by commit) | none | 1 request per file, rate limited, 1 MB cap | possible fallback, weaker than 4 |
| 4. **On-demand partial clone + content-addressed fetch** | **yes (by blob id)** | **only blobs actually read** | one `git fetch` per missing commit, then lazy blob fetches | **recommended** |
| 5. Shared object store (S3/GCS bucket of blobs keyed by sha) | yes | one copy of blobs read, shared by all machines | infra to run | later, if there are many servers |

### Recommended design (option 4)

1. When `read_blob` finds no clone, `git_workspace.ensure_partial_clone(repo)` creates a bare **blobless** clone
   (`git clone --bare --filter=blob:none --no-checkout`) under `WORKSPACE_ROOT`, authenticated with a fresh GitHub App
   installation token passed through the existing credential helper (as `sync_repository` already does), never persisted.
   Only commits and trees are downloaded (small).
2. If the indexed commit (`snapshots.commit_sha`, or a PR layer's head sha) is not present, fetch exactly that commit:
   `git fetch origin <sha>` (GitHub allows fetching reachable commits by id), or `refs/pull/<n>/head` for PR layers.
3. `git cat-file blob <blob_sha>` then fetches just that blob on demand (partial-clone promisor remote). The existing integrity
   check (`git_blob_id(data) == stored blob sha`) still applies, so a wrong byte cannot be served.
4. Concurrency: the existing per-repository file lock around clone operations; reads stay lock-free.
5. Bounded disk: a size cap per repository with `git maintenance`/prune of unreferenced blobs, since everything is re-fetchable
   by id.
6. Failure modes stay explicit: token cannot read the repository -> `ACCESS_DENIED`; commit gone from GitHub (force-push +
   gc) -> `OBJECT_MISSING`. The agent already treats these as "source unavailable, say so" rather than guessing.

Why not the Contents API (option 3) as the main path: it reads by path at a commit rather than by blob id, has stricter rate
limits and a 1 MB limit, and needs one HTTP request per file; the partial clone is content-addressed, batches naturally, and
reuses the code path and integrity check that already exist.

Work involved (not done): `ensure_partial_clone` in `app/services/git_workspace.py`, a call from `GitSourceReader` when the
clone is missing (behind a setting such as `PATCHPROOF_SOURCE_FETCH=on-demand`), tests with a local bare repository acting as
the remote (no GitHub calls), and a disk-cap job. The retrieval API and the database stay unchanged.

## B. Supabase round trips

### Measurements (live database, read-only, from this machine)

Latency per statement is about 80-90 ms. Counted with an SQLAlchemy `before_cursor_execute` listener:

| Call | Statements | Time |
|---|---|---|
| open one pinned read (scope + pin checks, MAIN scope) | 5 | ~880 ms |
| `get_effective_relationships`, symbol with 2 call rows, 0 edges | 9 | ~720 ms |
| same, 1 call row + 1 edge | 10-11 | ~0.9-4.9 s (one slow cold statement) |
| same, 9 call rows | 20 | ~1.8 s |
| each call through the agent's savepoint | +2 (SAVEPOINT / RELEASE) | ~+180 ms |

`effective_relationships` issues about 6 fixed statements, then **2 per call row** (`_sym_ref` for caller and target) and
**3 per edge** (two `_sym_ref` and a visibility count): an N+1 pattern. The cost grows with the number of rows, which is why
large symbols were slow.

### B1. Implemented: one pinned read per agent turn (agent layer only)

When the model asks for several tools in one turn, the Logic Agent runs them inside ONE pinned read transaction (each still in
its own savepoint, so a timeout or error in one does not affect the others). This saves one ~880 ms read-open per extra tool
call and keeps every call of the turn on exactly the same consistent database state. No retrieval code changed.

### B2. Proposed: batch the symbol lookups in `effective_relationships` (retrieval change, needs approval)

Collect every symbol id referenced by the call rows and edges, resolve them with one
`SELECT ... WHERE symbol_id IN (...)` (same `repo_id` filter as `_sym_ref`), and compute file visibility for all edge endpoints
with one query. Statements become constant (about 8) instead of `6 + 2*calls + 3*edges`; on the 9-row symbol above that is
20 -> 8 statements (~1 s saved). Correctness: identical results, because `_sym_ref` is a pure lookup by id inside the same
REPEATABLE READ transaction; the existing tests (`test_r7_resolved_relationships`, `test_pr_retrieval`) cover the outputs and
would be the acceptance check. Not done now because it changes stable retrieval code; it is small and isolated if approved.

### B3. Not recommended

* A longer-lived transaction for the whole review: the idle-in-transaction timeout and long-held snapshots on a shared
  database outweigh the ~880 ms saved per turn.
* Dropping the per-call savepoints: they are what keeps one timed-out tool from aborting the rest of the turn.
* Caching retrieval results across reviews: pins make results valid only for one head/generation; the agent already caches
  within a run (duplicate-call prevention).
