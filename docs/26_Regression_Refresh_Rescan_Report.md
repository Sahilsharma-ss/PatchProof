# 26. Regression: "Refresh and rescan" wiped CityMatch's indexed knowledge (2026-12-05)

## Symptom
After "Refresh and rescan", CityMatch showed 9 files (all assets), 0 symbols/calls/imports, yet status "Indexed". Before: 42 files,
398 symbols, 471 calls, 87 imports.

## Root cause (two layers)
1. **Trigger (environment).** The backend is started from `Patch Proof/.venv`, which lacks `sqlglot`, `tree-sitter-html` and
   `tree-sitter-css` (all in `requirements.txt`; the venv also has tree-sitter 0.27.0 instead of the pinned 0.26.1). The JavaScript,
   HTML, CSS and SQL extractors therefore could not be imported. The global `python3` has all of them, which is why every test run
   and shell check passed. Evidence: `/proc`-equivalent (`ps eww`) of the running server shows `VIRTUAL_ENV=.../Patch Proof/.venv`;
   importing the modules with that interpreter fails; the stored scan messages say `No module named 'sqlglot'` etc.
2. **Defect (code).** A file whose language is known but whose extractor failed to load was put in `ParseResult.unsupported` and left
   out of `ParseResult.files`. `persist_parse_result(detect_deletions=True)` then treated every stored file not in the result as
   deleted and hard-deleted it (cascading its symbols, calls, imports). The scan finished `COMPLETED`, the snapshot stayed `READY`.
   The same flaw existed in `build_plan` (`deleted = stored - parseable`), i.e. in the S2 engine, the S4 rebuild path and the S6
   overlay. The S4 safeguards did not engage because (a) the Refresh route uses the legacy `ingest`/`run_parse_stage` path
   (`index_generation` 0, no `tree_digest`), and (b) the engine's tree-digest check compares the database with the same incomplete
   file list, so it would have agreed with the wrong result.

Retrieval displayed the correct (damaged) snapshot; MAIN's rows were really replaced in place (33 files deleted by scan
`ddfe22ee`, 2026-12-05 16:29 UTC; a second scan at 16:30 confirmed 9 unchanged).

## Affected data
* `AshirwadKumar950/CityMatch` (github id 1157658093, repo `5a1e9735`): 33 of 42 files removed. **Restored.**
* `AshirwadKumar950/SmartEcommerseDB`: the same bug at 16:32 UTC: 7 of 11 files removed (before: 11 files, 410 symbols, 226 calls,
  11 imports; now 4 files, 0 symbols). **Not touched; awaiting a decision.**
* A second, older row `AshirwadKumar950/CityMatch` (github id -1, repo `8e27caa0`) was never affected and still holds 42 files /
  398 symbols / 471 calls / 87 imports at the same commit; it served as the independent reference and was not modified.
* ClubActivityManager and ShapesDemo: untouched (verified by counts).

## Fix
* `app/services/parser/availability.py`: `guard_extractors` refuses the run, before anything is written, when an extractor failed to
  load for any language present in the tree, or when a stored file is now unextractable. The message names the missing module and the
  install command.
* Applied in `run_parse_stage` (legacy Refresh path), `build_plan` (engine, rebuild, overlay, reconcile).
* Defence in depth: `persist_parse_result` never deletes a path reported as `unsupported`.
* Result of a refused scan: scan `FAILED` with the explanation, MAIN untouched, first scans leave no partial index.

## Regression tests (`tests/integration/test_rescan_extractor_unavailable.py`)
1. Through the real route `POST /api/repositories/{id}/clone` (the Refresh and rescan flow): index a mixed JS/HTML/CSS/Python/PNG repo,
   break the three extractors, click refresh again: files, blob shas and symbol count unchanged, last scan `FAILED` with the message;
   repair the environment: the next rescan completes with identical data.
2. First scan with broken extractors publishes nothing (`FAILED`).
3. `persist_parse_result` keeps files reported as unsupported.
4. `build_plan` and `index_workspace` raise instead of planning deletions; generation and rows unchanged.
5. Guard rules. Without the fix, tests 1-4 fail (verified by stashing the fix: 4 files deleted, scan READY).

## Restoration of CityMatch
Backup first (`~/PatchProofBackups/supabase-public-pre-citymatch-rebuild-20261205-220543.dump`, listed OK), then an engine full shadow
rebuild at the stored commit `8e4df32` with the correct interpreter (atomic swap, generation 1, tree digest stored).

| | before rescan (reference row) | damaged | rebuilt |
|---|---|---|---|
| files | 42 | 9 | 42 (30 js, 2 css, 1 html, 9 asset) |
| symbols | 398 | 0 | 398 (same set of file/name/type/line) |
| calls | 471 | 0 | 471 (same call sites) |
| imports | 87 | 0 | 87 |
| entity references | 16 | 0 | 16 |
| call resolution | 33 EXACT, 9 INFERRED, 188 EXTERNAL, 241 UNRESOLVED | | 42 EXACT, 202 EXTERNAL, 227 UNRESOLVED (newer resolver; not claimed identical) |
| parse status | 41 PARSED, 1 PARTIAL (InfoForm.jsx) | | 42 PARSED |

## Not fixed / follow-ups
* The server's `.venv` is still stale: until `pip install -r requirements.lock.txt` is run in it, Refresh now fails loudly instead of
  destroying data. A startup self-check (log/health endpoint listing unavailable extractors) is advisable.
* A rebuild swap deletes the old MAIN snapshot, and `scans` cascade with it: the scan history of a rebuilt repository disappears
  (including the evidence of this incident for CityMatch). Scan rows should be re-pointed or kept.
* The Refresh route still uses the legacy ingest path instead of the engine.
