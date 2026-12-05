# 25. M2 stages S5-S6: impact analysis and pull request overlay

Commits `0edcb8b` (S5) and `709f7bd` (S6), local only, nothing pushed. Migrations 0011 and 0012 were applied to live Supabase
on 2026-12-05 under the user's explicit authorization (conditional on S6 acceptance), after a verified backup. S7 is not started.

## S5: impact analysis
* Lattice NONE < UNCERTAIN < IMPACTED per (node, channel CONTRACT/BEHAVIOR, name); BFS fixpoint with an independent worklist oracle
  (the tests compare the two). Seeds come from symbol fingerprints (contract hash, body hash) of changed files; language-aware
  semantic hashes (Python `ast`, tree-sitter JS/TS/Java without comments) prune comment/format-only files; languages without a
  hash are never pruned. Budgets (50,000 nodes, distance 60) mark a run `truncated`.
* Edges: resolved calls/imports/references, ambiguous candidates, name matches (UNCERTAIN), hierarchy, dispatch, file imports,
  file content. EXACT references can be impacted (correction 1).
* Results in `impact_runs` / `impact_nodes` (0011). Runs on the OLD graph before apply; never blocks indexing.
* Cost on gson: median commit 4.8 s -> 5.7 s (+19 %). Honest limits: broad UNCERTAIN sets (about 1,000-1,600 nodes on real
  commits), class seeds are broad (body hash includes methods), rebuild swaps skip impact.

## S6: pull request overlay (override-based)
* A PR snapshot stores only added/modified files and DELETED tombstones; MAIN's files are read through `effective_files`. The whole
  layered view is resolved (`resolve_incremental(full=True, overlay=ctx)`); results for PR-owned rows are written in place and
  results for MAIN-owned rows that differ from MAIN's stored result become overrides (`pr_resolution_overrides`,
  `pr_edge_overrides`), so unchanged files that resolve differently under the PR are covered (correction 2). The effective-view
  rule is one pure function (`overlay_view.apply_overrides`).
* Base consistency (correction 3): `snapshots.base_generation` records MAIN's generation; the build holds `FOR SHARE` on MAIN's
  row (MAIN publication takes it `FOR UPDATE`) and refuses (`StaleBase`) if the generation moved; `is_current` / `require_current`
  gate any reader; after each MAIN publication stale layers are requeued (`PR_OVERLAY`, lane `PR:<n>`); a shadow rebuild swap
  deletes layers of the retired base first and queues their rebuild.
* Entry points: `pull_request` webhooks (opened/reopened/synchronize/ready_for_review, base-change edits; only for the tracked
  base; closed always cleans up), `handle_pr_overlay` (3 retries on StaleBase, `BaseUntrusted` hands off to a FULL job),
  `git_workspace.checkout_pull_request` (fetch `refs/pull/<n>/head`, detached worktree, main tree untouched).
* PR impact runs against the base graph with `own_rows_only`.

## Evidence
| Check | Result |
|---|---|
| Layered view == fresh full index of the PR tree, random PRs (6 seeds x 4 steps, python+js) | identical |
| Same on gson, PR of 1 file and of 29 files (10 commits) | identical (build 6.3 s and 8.4 s; main index 12.8 s) |
| Scenarios: deleted imported module, retargeted calls, hierarchy edge override, broken syntax, two PRs, rebuild | identical |
| MAIN rows (exact md5 incl. ids and timestamps) unchanged by builds and by deletion | pass |
| Mutation: overrides not stored | 8 of 22 overlay tests fail |
| Strict suite, hardened DB | 1,538 passed |

## Limitations
* The overlay resolves the whole layered view: O(repository), about 4-9 s on gson; no incremental PR rebuild.
* No PR retrieval API yet; readers must call `require_current` and use `apply_overrides` (design in docs/23).
* No scan row is written for PR builds. A PR from a fork needs no extra credentials (base repository ref), untested against GitHub.
* Name-seed and EXTERNAL-receiver assumptions from S5 remain; the same-name-function scenario does not require overrides, so it is
  a regression guard, not proof of ambiguity handling.
* Live: the three registered repositories were not reindexed; they have no impact or PR rows yet.
