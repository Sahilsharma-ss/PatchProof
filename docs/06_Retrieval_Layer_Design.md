# Step 2: Repository Retrieval Layer — design (awaiting approval; no code written)

Scope: a read-only layer over the Repository Knowledge Base, used by the frontend (through thin HTTP routes) and,
later, by AI agents (by direct Python calls). Out of scope: resolver, embeddings, agents, test generation, sandbox.

## 1. Assessment of the existing backend

What exists and helps:

| Area | State |
|---|---|
| Schema | `files`, `symbols`, `parameters`, `variables`, `function_calls`, `imports`, `relationships`, `snapshots`, `scans`. Composite FKs `(repo_id, x_id)`; every table carries `repo_id`. |
| Indexes | Cover the main paths: `files (repo, snapshot, path)` unique, trigram on path; `symbols (repo, file)`, `(repo, parent)`, `(repo, qualified_name)`, trigram on name and qualified name, GIN on `search_vector`; `function_calls (repo, source_symbol / source_file / called_name / target_symbol)`; `imports (repo, file)`; `parameters (repo, symbol)`; `scans (repo, started_at)`. |
| Overlay seam | SQL function `effective_files(snapshot_id)` (PR layer over MAIN), `effective_symbols`, `broken_call_references`, views `symbol_edges`, `file_dependencies`. |
| Identity | `files.git_blob_sha` (sha of the bytes the scanner read; set for FAILED files as well since M2: it identifies the source, `parse_status` says whether facts exist), `snapshots.commit_sha`, `files.extra.encoding`. |
| Auth | `deps.current_user` (DB session cookie); `repo_registry.user_can_access`, 404 for "not yours" (same as "unknown"). Repositories are addressed by GitHub repository id in URLs. |
| Git | `git_workspace`: one full clone per repository, `repo_path(full_name)`, per-repo lock, symlinks disabled. It can sync and read HEAD; it cannot read objects at a commit. |
| Tests | Real-PostgreSQL integration fixtures, TestClient with faked GitHub, 187 passing tests. |

Gaps that matter for retrieval (detailed in section 13):

1. Symbols store **lines only** (`start_line`, `end_line`, `decorated_start_line`). There are no byte offsets or columns. Calls keep a byte `column` in `extra`.
2. The extractors do not split lines the same way: Python uses `\r\n | \r | \n`; the tree-sitter languages count `\n` only.
3. `symbols` has no `snapshot_id`; the snapshot is reached through `files`. Every symbol query must join `files`.
4. Per-scan file results are not stored; only counters and one error text per scan.
5. No response schemas, pagination helpers or error format exist yet.
6. Authorization is application-level only (the backend role bypasses row-level security).

## 2. Proposed architecture

```
 FastAPI route (thin)            Agent tool (later)
        |  RepoAccess               |  RepoAccess (from the review job)
        v                           v
   ┌───────────────── RetrievalService ─────────────────┐
   │  scope resolution  ->  queries/*  ->  schemas      │   no FastAPI, no HTTP
   │                      git_source (commit-aware)     │
   └──────────────┬──────────────────────┬──────────────┘
              PostgreSQL            git object store (clone)
```

Rules:

- **Capability objects.** Every service method needs a `RepoAccess` (proof that this user may read this repository) and resolves a `SnapshotScope` (repo + snapshot + commit + kind). No function accepts a bare repository id.
- **One transaction per request**, `REPEATABLE READ, READ ONLY`, set before the first statement. All queries in a response see one consistent state even if a scan commits meanwhile, and a bug cannot write.
- **One seam for layers.** `layer_files(scope)` returns the files visible in the scope. MAIN: a plain filter. PR (later): `effective_files(snapshot_id)`. Everything else joins to it.
- **Pydantic models are the contract** for both the routes and the agents (`model_dump()` for tools).
- **Raw versus resolved is explicit in the type system.** Calls and imports are returned as `RawCall` / `RawImport` with `reference_kind: "RAW"` and the stored `resolution` (today always `PENDING`). A different type, added later with the resolver, carries resolved edges.

## 3. Module structure

```
backend/app/retrieval/
  __init__.py        public surface: RetrievalService, errors, schemas
  access.py          RepoAccess, authorize_repository(), system_access() for jobs
  scope.py           SnapshotScope, resolve_scope(), layer_files()
  errors.py          RetrievalError -> NotFound, InvalidArgument, SnapshotNotReady, SourceUnavailable, LimitExceeded
  limits.py          page sizes, source limits, clamp helpers
  schemas.py         Pydantic v2 response models
  paths.py           normalize_repo_path() (traversal and shape checks)
  lines.py           language-aware line splitting, byte<->char column helpers
  git_source.py      GitSourceReader: read blob at commit, size and binary checks, integrity check
  queries/
    repository.py    summary, snapshot info
    files.py         list, tree, file detail
    symbols.py       outline, detail, search, lookup by (path, qualified_name)
    references.py    raw calls, raw imports, name-only call matches
    scans.py         scan list, scan detail, parse problems
  service.py         RetrievalService facade (one method per function in section 4)
backend/app/routes/retrieval.py        thin router, error mapping
backend/tests/unit/retrieval/          pure tests (paths, lines, limits, git_source)
backend/tests/integration/test_retrieval_*.py
```

No existing module is changed, except registering the router in `main.py`.

## 4. Retrieval functions

| # | Method | Responsibility |
|---|---|---|
| 1 | `get_repository_summary()` | Repository metadata, MAIN snapshot state, counts (files by language and parse status, symbols by type, calls and imports by resolution). Replaces the ad-hoc part of `/status` later. |
| 2 | `get_snapshot_info()` | Snapshot kind, commit, branch, status, timestamps, last scan, `source_available` (clone and commit present). |
| 3 | `list_files(...)` | Filtered, paginated file list (path prefix, language, parse status, tests only, substring). |
| 3b | `get_directory(path)` | One level of the tree: sub-directories with file counts, and files. |
| 4 | `get_file(path)` | Metadata, parse quality, module/package, exports, counts of symbols, imports, calls. |
| 5 | `list_file_symbols(path, tree)` | Outline, flat or nested, ordered by line. |
| 6 | `get_symbol(symbol_id, include)` | Detail: signature, return type, parameters, parent, children (brief), variables (optional), curated language metadata, docstring, parse quality. |
| 6b | `get_symbol_by_name(path, qualified_name)` | Stable lookup key, also used across layers later. |
| 7 | `search_symbols(...)` | Search by name, type, language, path; modes exact, prefix, substring, fuzzy, text. |
| 8 | `list_symbol_calls(symbol_id)`, `list_file_calls(path)` | Raw calls made by a symbol or file. |
| 8b | `find_call_sites_by_name(name)` | Raw call sites whose called name equals the string. Labelled `NAME_ONLY`; never "callers". |
| 9 | `list_file_imports(path)` | Raw imports with flags (star, relative, static, conditional, type-only). |
| 10 | `get_file_source(path, start_line, end_line)` | Source at the indexed commit, bounded. |
| 11 | `get_symbol_source(symbol_id, context_lines)` | Source of one symbol, line-granular. |
| 12 | `list_scans()`, `get_scan(scan_id)` | History and details of scans of this repository. |
| 13 | `list_parse_problems(status)` | PARTIAL and FAILED files with the parser's message. |

## 5. Contracts

Common envelope (every response):

```json
{
  "snapshot": { "kind": "MAIN", "commit_sha": "8e4df32e…", "indexed_at": "2026-12-03T08:52:07Z" },
  "data": { },
  "page": { "limit": 50, "offset": 0, "returned": 50, "has_more": true, "total": null }
}
```

`page` appears only on lists. `total` is filled only with `include_total=true`. Errors keep the existing shape and add a code:
`{ "detail": "Repository not found.", "code": "NOT_FOUND" }`.

Parse quality (attached to every file, and to every symbol, call and import by its file):

```json
{ "status": "PARTIAL", "message": "SyntaxError: unexpected syntax near line 383", "complete": false }
```

`complete` is false for PARTIAL and FAILED. A symbol from a PARTIAL file is flagged: its data is usable but may be incomplete.

Symbol brief (lists, search, outline):

```json
{ "symbol_id": "…", "name": "handleSubmit", "qualified_name": "InfoForm.handleSubmit", "type": "FUNCTION",
  "file_path": "frontend/src/components/InfoForm.jsx", "language": "javascript",
  "start_line": 120, "end_line": 168, "visibility": null, "parent_symbol_id": "…",
  "parse": { "status": "PARTIAL", "complete": false, "message": "…" } }
```

Symbol detail adds: `signature`, `return_type`, `docstring`, `decorated_start_line`, `parameters[]`
(`position, name, type, default, kind`), `variables[]` (optional), `children[]` (briefs), `metadata`
(allow-listed: `tags, modifiers, decorators, base_classes, interfaces, type_parameters, raises,
handled_exceptions, free_names, free_name_kinds, accessed_attributes, exported_as`), `complexity`, `body_hash`,
`call_count`.

Raw call:

```json
{ "reference_kind": "RAW", "call_id": "…", "called_name": "totalArea", "receiver": null,
  "callee_expr": "totalArea", "call_kind": "NAME", "line": 7, "column_byte": 12,
  "arguments": ["list"], "flags": { "await": false, "new": false, "super": false, "self": false, "method_ref": false },
  "resolution": "PENDING", "resolved": false, "target_symbol_id": null, "resolution_method": null,
  "source_symbol_id": "…", "source_symbol": "report", "file_path": "src/main.js" }
```

`resolved` is true only when the database holds a resolver result (`resolution` in EXACT / INFERRED /
EXTERNAL) and `target_symbol_id` is set. A matching name never sets it.

Source slice:

```json
{ "path": "src/shapes.js", "commit_sha": "182e792…", "blob_sha": "0644909…", "encoding": "utf-8",
  "start_line": 15, "end_line": 24, "total_lines": 38, "truncated": false,
  "integrity": "VERIFIED", "line_granular": true, "text": "export class Circle extends Shape {\n…" }
```

## 6. Endpoints (all GET, all under `/api/repositories/{repository_id}`; `repository_id` = GitHub id)

| Endpoint | Function |
|---|---|
| `/summary` | 1 |
| `/snapshot` | 2 |
| `/tree?path=` | 3b |
| `/files?path_prefix=&language=&parse_status=&is_test=&q=&limit=&offset=` | 3 |
| `/file?path=` | 4 |
| `/file/symbols?path=&tree=` | 5 |
| `/file/imports?path=` | 9 |
| `/file/calls?path=&limit=&offset=` | 8 |
| `/file/source?path=&start_line=&end_line=` | 10 |
| `/symbols/search?q=&mode=&type=&language=&path_prefix=&limit=&offset=` | 7 |
| `/symbols/by-name?path=&qualified_name=` | 6b |
| `/symbols/{symbol_id}?include=variables,children` | 6 |
| `/symbols/{symbol_id}/calls` | 8 |
| `/symbols/{symbol_id}/source?context=` | 11 |
| `/references/call-sites?name=&limit=&offset=` | 8b (name-only, labelled) |
| `/scans`, `/scans/{scan_id}` | 12 |
| `/parse-problems?status=PARTIAL|FAILED` | 13 |

File paths travel in the **query string**, never in the URL path, so slashes and `..` never reach routing.
Every endpoint accepts an optional `snapshot`; in this step only `main` is accepted.

Example: `GET /api/repositories/123/symbols/search?q=handle&mode=prefix&type=FUNCTION&limit=2`

```json
{ "snapshot": { "kind": "MAIN", "commit_sha": "8e4df32e…" },
  "data": [ { "symbol_id": "…", "qualified_name": "Login.handleLogin", "type": "FUNCTION", "file_path": "frontend/src/pages/Login.jsx", "start_line": 13, "end_line": 49, "parse": { "status": "PARSED", "complete": true } },
            { "symbol_id": "…", "qualified_name": "Navbar.handleLogout", "type": "FUNCTION", "file_path": "frontend/src/components/Navbar.jsx", "start_line": 6, "end_line": 11, "parse": { "status": "PARSED", "complete": true } } ],
  "page": { "limit": 2, "offset": 0, "returned": 2, "has_more": true, "total": null } }
```

## 7. Database query strategy

- Entry point is always `files` filtered by `(repo_id, snapshot_id)` (uses the unique path index). A symbol, call or import is only returned if its file is in the scope; a symbol id from another repository or layer gives `NOT_FOUND`.
- **No N+1.** Lists are one query. Detail uses one query per relation (symbol, parameters, children, variables), each with `= ANY(:ids)`. There are no ORM relationships and no lazy loading.
- Summary: grouped aggregates with `count(*) FILTER (...)`; at most five queries.
- Pagination: `limit` default 50, max 200; `offset` max 10 000; deterministic ordering with a unique tie-breaker; `has_more` by fetching `limit + 1`. Keyset cursors are a later optimization (decision D1).
- Directory tree: one query that groups by the first path segment after the prefix; trigram index supports the prefix match.
- Symbol search: exact on the btree (`repo, qualified_name`), prefix and substring on the trigram indexes, fuzzy with `%`/similarity, text on `search_vector`. Rank: exact, prefix, substring, fuzzy; then name, path, line.
- Raw calls by symbol and by file use the existing source indexes; by name uses `(repo, called_name)` and then joins `files` for the snapshot.
- Guards: `statement_timeout` (5 s) per request; `READ ONLY`; response caps (section 9).
- Query-count assertions in tests keep N+1 from creeping back. A synthetic large-repository check (100k symbols) is part of hardening.

## 8. Source retrieval

1. Authorize, resolve scope, look the file up **in the database** for this snapshot (this alone prevents arbitrary-path reads).
2. Read the blob with `git cat-file blob <git_blob_sha>` (exact content, no path involved). Fallback `git show <commit>:<path>` when no blob id is stored. Never the working directory (it is moved by hard reset on every refresh).
3. Integrity: sha1 of the returned bytes must equal `git_blob_sha`, otherwise `integrity: "MISMATCH"` (for example a `.gitattributes` end-of-line rewrite).
4. Decode with the stored encoding (`files.extra.encoding`), replacement on invalid bytes.
5. Slice lines with the **same rule as the extractor of that language** (Python `\r\n|\r|\n`; JS, TS, Java split on `\n` only, so a trailing `\r` stays on the line). A symbol's range is `decorated_start_line .. end_line`.
6. Symbol source is **line-granular**: whole lines, which can include other code on the same line. Exact ranges would need stored columns (decision D2).
7. Limits: file text 256 KiB by default (hard 1 MiB), at most 2 000 lines per request, symbol source at most 500 lines, context at most 50 lines; binary content (NUL in the first 8 KiB) is refused; `truncated` is always reported.
8. Byte columns: calls expose `column_byte` (what the parser measured) and `column_char` (converted using the line text) so a UI never highlights the wrong characters on non-ASCII lines.
9. Missing clone or commit gives `SOURCE_UNAVAILABLE` (409), never a fallback to other content.

## 9. Authorization and security boundaries

- `authorize_repository(db, user, github_repo_id)` returns `RepoAccess` or `NOT_FOUND`; identical answer for unknown and not-yours.
- Scope resolution loads the snapshot by `(repo_id, snapshot_id)`; scans and symbols are checked against `repo_id` and the scope.
- Path validation (`paths.py`): reject empty, absolute, drive letters, backslash, NUL, any `..` segment, over 1 024 characters; compared byte-exactly with indexed paths. Even a path that passes is only a database equality key.
- Git commands: argument lists, `shell=False`, commit and blob ids matched against `^[0-9a-f]{40}$`, a timeout, output size limits.
- No server paths, tokens or clone locations appear in responses.
- Source, docstrings and AI-visible text are returned as data in JSON.
- Agents use the same service with a `RepoAccess` created for the review job (`system_access(db, repo_id, reason)`, explicit and logged); they never go through HTTP.
- Not provided here: rate limiting, audit trail of reads (noted for later).

## 10. Supporting the PR overlay later

- `SnapshotScope.kind` and `base_snapshot_id` already exist. `layer_files(scope)` switches to `effective_files(snapshot_id)`; symbols, calls, imports and parameters already hang off files, so they need no change.
- Each returned file or symbol carries `layer` (`PR` or `BASE`) and `change_type`; the commit used for source is the **file's own snapshot commit**, so a PR scope reads PR files at the PR head and untouched files at the MAIN commit.
- The PR builder must fetch the PR head objects into the same clone; retrieval then needs no special case, because it reads by blob id.
- Cross-layer mapping uses `(file_path, qualified_name)`, exposed by `get_symbol_by_name`.
- `snapshot=pr:<number>` or a snapshot id is validated to belong to the repository; authorization is unchanged.
- A later `references/broken` endpoint can expose `broken_call_references`.

## 11. Testing strategy

Unit (no database): path validation fuzz (traversal, NUL, absolute, unicode), line slicing per language (CRLF, lone CR, U+2028, BOM), byte-to-character columns, limits and clamping, git reader against temporary repositories (two commits, rewritten history, binary file, large blob, Latin-1 file, `.gitattributes` EOL).

Integration (real PostgreSQL, as in Step 1):

- authorization: owner reads; another user gets 404; unauthenticated gets 401; invalid and unknown ids;
- isolation: two repositories with identical paths and symbol names; ids from another repository or snapshot never resolve;
- correctness: files, tree, outline (nested), symbol detail, parameters, parents, metadata keys;
- search: every mode, filters, ordering, pagination stability, caps;
- raw references: calls and imports remain `PENDING`, `resolved: false`; name-only matching never sets `resolved`;
- source: at two different commits, unicode, nested symbols, PARTIAL files, deleted and missing files, truncation, integrity;
- states: empty repository, snapshot BUILDING or FAILED (`409`), repository without a snapshot, missing clone;
- consistency: a scan committing between two queries does not change one response (REPEATABLE READ);
- N+1 guard: query counts per endpoint stay constant as data grows;
- read-only: an attempted write inside a retrieval session fails.

All existing 187 tests keep running unchanged; retrieval adds its own files.

## 12. Incremental plan

| Step | Content | Done when |
|---|---|---|
| R0 | errors, limits, paths, lines, access, scope, schemas, `git_source`, transaction helper | unit tests green |
| R1 | summary, snapshot, scans, parse problems, router skeleton, error mapping, auth tests | authorization and isolation tests green |
| R2 | files list, tree, file detail | tree and detail correct on fixtures |
| R3 | outline, symbol detail, by-name, search | search, pagination and nested symbols tested |
| R4 | raw calls and imports, name-only call sites | `resolved` is never true without a stored result |
| R5 | file and symbol source | commits, unicode, limits and integrity tested |
| R6 | hardening: query counts, large synthetic repository, timeouts, docs | latency and query-count budget met |

One commit per step, tests first; nothing pushed.

## 13. Limitations to address

| # | Limitation | Proposal |
|---|---|---|
| L1 | No columns or byte offsets for symbols | v1 line-granular and labelled; add `start_col`/`end_col` (bytes) later only if exact ranges are needed (D2) |
| L2 | Line rules differ by language | language-aware slicer, tested |
| L3 | No `snapshot_id` on symbols | join through files; acceptable, indexed |
| L4 | Per-scan file results not stored | scan detail = counters and error text, plus the snapshot's current problem files; per-scan file table deferred (D7) |
| L5 | PARTIAL error line is only inside the message text | return the message; structured line later |
| L6 | `git_blob_sha` is computed from worktree bytes | verify with `cat-file`; report `integrity` |
| L7 | BUILDING/FAILED snapshots hold a placeholder commit | serve READY only; others return `SNAPSHOT_NOT_READY` |
| L8 | `extra` JSON is language-specific and implicit | allow-listed metadata keys with contract tests |
| L9 | Authorization is application-level only | retrieval is the enforcement point; isolation tests are mandatory |
| L10 | Search text mode does not split camelCase | use trigram for partial names; document |
| L11 | Real data is tiny (about 100 symbols) | synthetic scale test in R6 |
| L12 | No response or error conventions | introduce them here, compatible with the existing `detail` field |

## Decisions needed before coding

- **D1** Pagination: offset with hard caps now (recommended) or keyset cursors now.
- **D2** Symbol source: line-granular now (recommended) or add stored columns first.
- **D3** Repository addressed by GitHub id in URLs (recommended, matches today) or by internal UUID.
- **D4** Per-request `REPEATABLE READ, READ ONLY` transactions (recommended).
- **D5** Source limits: 256 KiB file, 500-line symbol, 2 000-line request.
- **D6** Include the name-only `call-sites` endpoint now (recommended, clearly labelled) or wait for the resolver.
- **D7** Store per-scan file results now or defer (recommended: defer).

---

# Addendum: approved decisions and additional safeguards

All seven decisions D1–D7 were approved as recommended. Seven further safeguards are part of the design.

## S1. Access and scope objects come only from controlled issuers

`RepoAccess` and `SnapshotScope` cannot be constructed by callers:

- Their constructors require a module-private issuer token; calling them directly, or copying them
  (`copy`, `dataclasses.replace`, pickling), raises. They are immutable.
- Only `authorize_repository()` / `system_access()` (access) and `resolve_scope()` (scope) issue them, and each issuer
  performs the database check at that moment (user linked to repository; snapshot belongs to repository and is READY).
- A scope is bound to the exact access object it was issued for. `RetrievalService` rejects a scope issued for a
  different access, an object created with `object.__new__`, or one whose seal is missing.
- Defence in depth: even with valid objects, every query is still filtered by `repo_id` and the snapshot.
- Honest limit: Python cannot stop hostile code running inside the same process. The seal prevents accidents and
  casual misuse; the real boundary is the router dependency plus review of every issuer call site.

## S2. Git object retention

Source is read from commits that were indexed, possibly long ago, so the clone must keep them.

- **Pinning.** After a scan publishes a snapshot, its commit is pinned with a ref `refs/patchproof/indexed/<sha>` in the
  clone (done in R5). A pinned commit is reachable and is not removed by `git gc` after a force-push upstream. Without
  a pin, `fetch --prune` plus automatic gc can delete an old commit's objects (default grace: two weeks).
- **Clones made before pinning** are unpinned; they are pinned the next time a scan publishes, and a missing object is
  reported, not hidden.
- **Missing objects**: `SOURCE_UNAVAILABLE` with a reason (`CLONE_MISSING`, `OBJECT_MISSING`, `SHALLOW_CLONE`,
  `READ_FAILED`). There is no fallback to the working directory or to another commit.
- **Shallow clones** are detected (`git rev-parse --is-shallow-repository`). Today's clones are full; if shallow cloning is
  ever introduced, historical snapshots must be pinned and deepened or marked unavailable.
- **Concurrent cleanup.** A clone directory may be removed or replaced while a read runs; every failure while reading is
  turned into `SOURCE_UNAVAILABLE`. Reads take no write lock, and the per-repository sync lock is not held while reading.
- Retention policy: never delete a clone, `git gc --prune=now`, or drop `refs/patchproof/*` while a snapshot still
  references the commit.

## S3. Symbol source is line-granular

Every symbol-source response says so explicitly: `line_granular: true`, the exact `start_line`/`end_line` returned, the
requested range, `truncated`, `lines_omitted`, `total_lines`, and the commit and blob it came from. It is whole lines, so
it can include neighbouring code on the first and last line; it is not an exact byte range of the symbol. Nothing in the
API or its documentation implies byte-exact extraction.

## S4. Bounded fuzzy search

- Query length: 1–100 characters; fuzzy mode needs at least 3; control characters rejected.
- `%`, `_` and `\` are escaped in prefix and substring modes.
- Fuzzy mode sets `pg_trgm.similarity_threshold` locally (0.3), requires the trigram operator (index-assisted), caps
  candidates and results, and runs under the request's `statement_timeout`.
- Ranking is deterministic: match class (exact, prefix, substring, fuzzy), similarity, name, file path, line, id.
- No embeddings and no vector search.
- Known scale limit: the existing trigram indexes are not scoped by repository, so at very large multi-tenant scale a
  composite `(repo_id, name)` trigram index (extension `btree_gin`) would be needed. That is a schema change and is
  documented for R6 and a later approval; nothing in the live schema is changed here.

## S5. `(path, qualified_name)` is not a unique symbol key

Overloads, property setters, conditional redefinitions and repeated definitions share one qualified name in one file
(for example `Account.total` getter and setter, `conv` overloads). So:

- `get_symbol_by_name` returns **all candidates** (`matches[]`, `ambiguous`), ordered by start line, each with
  `definition_index`, `signature`, `start_line` and `body_hash`, and accepts optional `line` / `definition_index` to pick one.
- The stored `parser_symbol_id` (`path::qualified_name#N`) is unique **within a snapshot** only; `#N` can shift between
  snapshots when a definition is added above it.
- For the future PR overlay, cross-layer matching is a heuristic: match on path (or `old_path` for renames), qualified
  name, then disambiguate with signature and body hash; ambiguous or unmatched results are reported, never guessed.

## S6. PR overlays are anchored

A PR snapshot records `base_snapshot_id`, `base_commit_sha` and `head_sha`. The MAIN snapshot row is **mutable**: it is
updated in place on every scan. So a PR overlay must be read against the base it was built on:

- `SnapshotScope` carries `base_commit_sha` and `head_sha`; for a PR scope the resolver verifies
  `base_snapshot.commit_sha == pr.base_commit_sha`. If MAIN has advanced the scope is reported `BASE_ADVANCED`
  (stale), not silently read against the newer MAIN.
- A PR's source is read at its own head commit, and its untouched files at `base_commit_sha`, never at "whatever MAIN is now".
- Consequence for the PR phase: either rebuild the overlay when MAIN advances, or keep the base content immutable. This
  is a schema-level decision that must be approved then. In this step only MAIN is accepted.

## S7. Transaction consistency and Git availability are separate

- The `REPEATABLE READ, READ ONLY` transaction guarantees one consistent view of **database rows** for a response.
- It says nothing about Git. The clone can change, be unavailable or lack an object at any time.
- So no metadata endpoint depends on Git. `source_available` is an optional probe (`?check_source=true`), labelled as
  checked at request time and not transactional. Source endpoints return database facts (path, commit, blob) together
  with a separate source result or a `SOURCE_UNAVAILABLE` error.
- The commit used for reading comes from the same transaction as the rows, so rows and requested commit always agree.

---

# Implementation notes (kept current as phases land)

## R2 (files, tree, file metadata)

- **Ordering follows the database collation.** Files and directory entries are ordered by path / name using the
  database's default collation, which keeps the existing path index usable. The order is stable and repeatable for
  a given database, but it is **not identical across platforms** (for example `src/util_old/x.py` sorts before
  `src/util/deep/y.py` under some collations). Pagination is consistent within a database. A byte-order guarantee
  (`COLLATE "C"`) would need an extra index and is a schema change: deferred to R6 for a decision.
- **Directory boundaries.** `path_prefix=src` and `tree?path=src` match `src/...` and never `src2/...` or `src_old/...`.
- **LIKE safety.** Prefixes and the substring filter are escaped, so `%` and `_` in input or in directory names match literally.
- **A directory exists only if a file is below it.** An empty or missing directory returns `NOT_FOUND`; the root of an empty
  repository returns an empty listing.
- **Tree pages** are two queries: the grouped page of entries, then the file rows for the file entries of that page.
- Measured: `list_files` 2 statements, `get_directory` 2, `get_file` 2 (including the one-time scope lookup), identical for a
  12-file and a 61-file repository.

## R3 (symbols)

- **Search semantics.** Modes: `auto` (default: substring on name or qualified name, ranked exact name, prefix, substring),
  `exact` (case-sensitive, name or qualified name), `prefix` and `substring` (case-insensitive), `fuzzy` (trigram similarity
  on the *name* only), `text` (full-text over name, qualified name, signature and docstring; identifiers are not split, so
  `searchPlaces` is not found by `search`; use substring). Ties break by qualified name, file path, line, id.
- **Fuzzy is bounded:** query 3-100 characters, similarity threshold 0.3 set per request (`set_config`, local to the
  transaction), at most the best 1 000 candidates (so `offset + limit` above that is refused), index-assisted `%` operator,
  request timeout. No embeddings. The existing trigram indexes are not scoped by repository; at large multi-tenant scale a
  composite `(repo_id, name)` index (`btree_gin`) is the fix, which is a schema change deferred to R6.
- **By-name lookup returns all definitions.** `(path, qualified_name)` is not unique (property getter/setter, conditional
  redefinitions, overloads): `ambiguous` is true and every match is returned with `definition_index`, `start_line`,
  `signature` and `body_hash`. `line` / `definition_index` narrow it; `ambiguous` still reports that the name was shared.
  `definition_index` comes from the parser id suffix (`#N`), which is unique **within a snapshot** only.
- **Detail** is bounded (children 200, variables 500, variable values 200 characters) and reports truncation. `metadata`
  exposes an allow-list of extractor keys with enforced types, never raw `extra`.
- **Outline** is capped at 2 000 symbols per file with `truncated`; in tree form, symbols whose parent was cut become roots.
- Measured statements (identical for a small and a 150-function repository): search 1, fuzzy 3, outline 2, detail 5, by-name 1.
- Mutation testing note: two mutants are *equivalent* by design and cannot be caught by behaviour: dropping `repo_id` from the
  parameters lookup, and re-scoping the fuzzy page fetch, because UUID primary keys are globally unique and the ids already
  come from a scoped query. Those filters stay as defence in depth.

## R4 (raw references)

- **`resolved` is defined strictly.** A call or import is `resolved: true` only when the database stores a resolver result
  `EXACT` or `INFERRED` **and** a target. `AMBIGUOUS`, `EXTERNAL`, `UNRESOLVED` and `PENDING` are never resolved, even if a
  target column is filled; a target id is only returned when `resolved` is true. Today every call and import is `PENDING`.
  A matching name never sets any of this (tested with two definitions sharing a name and a call to it).
- **Name-only search is labelled in the payload**, not just the docs: `match_basis: "NAME_ONLY"` and a `warning` string.
  It matches the exact, case-sensitive called name.
- **Deviation from the first design: `column_char` is not returned.** Converting a byte column to a character column needs
  the source line, which means Git. To keep metadata endpoints independent of Git (safeguard S7), calls expose only
  `column_byte` (UTF-8 bytes, named as such). A client that fetches source can convert; R5 returns the line text it needs.
- **Bounded output:** at most 50 arguments per call and 200 characters per argument (on top of the extractors' own clipping).
- Calls are ordered by file, line, byte column, id (source order). Measured statements, identical for a small and a
  120-function repository: symbol calls 2, file calls 2, imports 2, call-sites 1.
- Equivalent mutant: deriving `is_relative` from `level > 0` or from a leading `.` coincide for today's extractors.

## R5 implementation notes (source from Git)

Endpoints: `GET /file/source?path&start_line&end_line`, `GET /symbols/{id}/source?context_lines`,
`GET /snapshot?check_source=true` (opt-in probe). Code: `lines.py`, `git_source.py`, `queries/source.py`.

- **Source of bytes is Git at the indexed commit, never the working directory.** The workspace is hard-reset on
  every refresh, so it can differ from the indexed commit. Content is read by the stored `files.git_blob_sha`
  (content-addressed, exact); if that object is gone or was never stored, by `commit:path`.
- **`integrity`**: `VERIFIED` (the bytes hash to the stored blob id), `MISMATCH` (Git's content at that path
  differs from what was indexed, e.g. an end-of-line conversion: line numbers may not line up, and the response
  says so), `UNVERIFIED` (nothing stored to compare with).
- **Line-granular (S3).** The unit is the whole line; a symbol's source may contain other code on its first or last
  line; `body_hash` cannot be re-verified from line slices. Text keeps original line terminators.
- **Line rule matches the extractor:** Python splits on `\r\n|\r|\n`; every other language on `\n` only. U+2028 and
  similar never split. A file ending in a terminator has no extra empty last line.
- **Decoding:** the scanner decodes non-UTF-8 files as UTF-8 with replacement. Source does the same and reports
  `decoding_lossy: true` rather than pretending the text is exact. UTF-16/32 files are refused (`SOURCE_NOT_TEXT`).
- **Limits:** 2000 lines and 1 MiB of text per response (cut at a line boundary; `truncated`, `lines_omitted`);
  symbols cap at 500 lines of the symbol itself (context lines are extra, max 50, clamped at file edges);
  blobs over 8 MiB are refused before reading (413); binary files refused (415).
- **Explicit failures (S2, S7), HTTP 409 `SOURCE_UNAVAILABLE` with `reason`:** `CLONE_MISSING`, `OBJECT_MISSING`,
  `SHALLOW_CLONE`, `PATH_NOT_IN_COMMIT`, `LINES_OUT_OF_RANGE`, `NO_LINE_RANGE`, `READ_FAILED`, `INVALID_REFERENCE`.
  There is no fallback to other content. Metadata endpoints never touch Git; the probe is opt-in and point-in-time.
- **Retention (S2):** after each successful scan the indexed commit is pinned with
  `refs/patchproof/indexed/<sha>` so a force-push + `fetch --prune` + gc cannot delete it (tested with a history
  rewrite and `gc --prune=now`; without the pin the commit is lost, also tested). Pins are never removed.
  Limitations: pinning is best-effort (failure is logged, ingestion continues); pins accumulate one ref per
  indexed commit; clones deleted from disk cannot be recovered (re-ingest restores them).
- **Not done / known:** file source for PR overlays (R-later); git subprocess per request (about 3 calls: probe,
  size, blob); no caching.

## R6 hardening: measurements, review and open proposals

Harness: `backend/tests/perf/retrieval_perf.py` (not collected by pytest; refuses databases without "test"/"perf" in
the name). Synthetic repository: 5,000 files, 100,000 symbols, 300,000 raw calls, loaded with SQL, `ANALYZE`d, then
every query run 4 times (median of 4 shown). Local PostgreSQL 17, warm cache, one connection, no network:
**the numbers show query shape and index use, not production latency** (Supabase adds network round trips and
shared hardware).

| Case (one request) | median ms | statements | notes |
|---|---|---|---|
| summary (counts over 300k calls) | 96-128 | 10 | grouped count, sequential scan; the slowest endpoint |
| tree root / directory | 4-7 | 5 | |
| files page / `q` / prefix | 2-4 | 5 | |
| files at offset 4,800 | 26 | 5 | cost grows with offset (cap 10,000) |
| file detail, outline, symbol detail, by-name | 2-3 | 5-7 | |
| search exact / prefix | 12-19 (48 with a second 100k-symbol repository present) | 5 | |
| search substring / fuzzy | 16-48 / 65-94 | 5 / 7 | fuzzy is bounded by a 1,000-candidate cap |
| symbol calls, file calls, call sites by name | 2-4 | 5-6 | |

With a **second** 100,000-symbol repository in the same database every search stayed under 100 ms median (max
160 ms), well below the 5 s statement timeout. Statement counts are constant per endpoint (no per-row queries);
this is asserted in the R2-R5 tests.

Review findings and decisions:

- **No N+1:** counts above do not depend on page size or data volume.
- **`summary` is the most expensive request** because it counts calls and imports by resolution. Acceptable now
  (about 0.1 s at 300k calls); if repositories grow 10x, store per-snapshot counters at scan time (schema change:
  proposal only, not applied).
- **Trigram indexes are not scoped by repository** (`ix_symbols_*_trgm`, `ix_files_path_trgm`). With one or two
  repositories this is invisible; with many large repositories a substring/fuzzy search scans trigram matches of
  other repositories before the `repo_id` filter. Proposal (needs explicit approval, not applied): a composite
  `btree_gin` index `(repo_id, symbol_name gin_trgm_ops)`, or partitioning by repository.
- **Ordering uses the database collation**; a `COLLATE "C"` index would make ordering index-driven and stable
  across servers (proposal only).
- **Authorization:** a test walks every route of the retrieval router (18, all GET): anonymous requests are
  refused; another user's repository gives the same 404 body as a repository that does not exist; every route uses
  the guarded dependency (a new route fails the route-table test until it is covered). Error bodies were checked
  for stack traces, SQL, driver names and server paths. `system_access` is still never imported by routes.
- **Concurrency:** four reader threads call summary, file, source, tree and search while the repository is
  re-ingested three times with changed content; no 5xx, and every source response matches its snapshot's commit.
  This is a smoke test (few threads, few scans), not a load test.
- **Not measured:** many concurrent users, a pooled connection limit under load, Supabase latency, repositories
  above 100k symbols in one snapshot, cold-cache behaviour.
