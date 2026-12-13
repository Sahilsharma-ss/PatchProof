# 34. Logic Agent V4

Status: **experimental, opt-in** (`LOGIC_AGENT_VERSION=logic-v4`). The default stays **logic-v3**. Its prompt and tool behaviour are frozen in
`app/agents/logic/profiles.py`, and its baseline results are kept in `backend/evals/logic/results/2026-12-12-logic-v3/`.

V4 is based on the analysis of one real review (a JavaScript PR with five known bugs). Nothing in the code, prompt or tests
names that repository, its files or its bugs. Every change is a general rule that applies to any PR.

## 1. What changed (profile `V4` in `profiles.py`)

| # | Change | Where | Why |
|---|---|---|---|
| 1 | Prompt: decide every lookup before the first tool call, then request them **in one turn** | `prompts.SYSTEM_PROMPT_V4` | Gemini resends the whole history on every turn, so each extra turn re-pays every earlier token |
| 2 | **Partial elision**: when a tool returns lines the agent has already seen, runs of ≥3 seen lines are replaced by `[lines a-b already shown above; not repeated]`. Those lines still count as seen, so evidence quoted from them still verifies | `tools.ToolBox._render` | 32% of the real review's prompt tokens were repeats of source already in context |
| 3 | **Callee definitions in the first message**: definitions of functions the changed code calls, when not already in context. Up to 6 callees and 2,500 tokens. A callee is shown whole if ≤60 lines, otherwise as its declaration plus its `return`/`throw` lines | `tools.ToolBox.callee_section` | The cross-file bugs the agent missed were all at call boundaries: the callee's return shape, its argument contract, or what it does with the data |
| 4 | Prompt: **verify every boundary**: callee returns (shape, wrapping, null/empty, errors returned or thrown), argument expectations (type, format, units, allowed values), and what the callee does with the data. Report each distinct bug as its own finding | `SYSTEM_PROMPT_V4` | Same as 3 |
| 5 | **Comment folding**: in files the PR did **not** change, runs of ≥10 lines that are ≥60% commented-out *code* are replaced by `[lines a-b: commented-out code, folded; request this exact range to read it]`. JSDoc, docstrings and prose comments are never folded. Original line numbers are kept. A request for an exact range inside the block shows it | `logic/folding.py`, `tools._file_part_v4` | One unchanged file was 72% commented-out code and was read three times |

V3 and V4 share all other code. That includes the Gemini thought-signature handling (unchanged), the RKB, retrieval, evidence verification and the persistence path.

### Folding safety
* Never applied to a file the PR changes, so the diff and the changed lines are always shown in full.
* Detection is conservative: a code-shaped regex must match at least 5 lines, and at least 60% of the block's non-blank lines.
* Across the whole PatchProof repository (85k lines) exactly one block qualifies: a real commented-out code block in a test file.
  In the analysed PR's repository, only the one 542-line block qualifies.
* Folded lines are **not** marked as seen. A finding cannot cite them unless the agent asks for them, and coverage does not count them.

## 2. Fixes outside the version profiles (apply to V3 too)

* **FILE_ADDED coverage** (`findings/coverage.py`): a file-level change, such as an added file with no symbol, is now reviewed
  when the agent saw lines 1..line_count. Before, it was always "not reviewed (no line range recorded)", which produced the
  misleading "6 of 7" in the real review. A partial read names the missing lines.
* **Coverage grammar** (`frontend/.../RunReport.jsx`): "1 of 1 changed symbol had its source…" and "1 was not looked at".
* **Timing instrumentation**: every agent result now has `timing`, which splits each turn into phases. The phases are callee_sources,
  llm_send (of which provider time and retry waits), tools and trace_flush. Metering time is split into reserve and record for LLM calls and for tools.

## 3. Latency investigation (item 5): measured, no architecture changed

`scripts/measure_review_overhead.py replay` replays the real review's 14 tool calls with a scripted model on a local copy of the
database and counts SQL round trips per step:

| Step (15 turns) | Round trips |
|---|---|
| pinned-read open | 112 |
| LLM budget reserve | 120 |
| LLM usage record | 105 |
| tool budget reserve | 126 |
| tool execution | 56 |
| tool trace record | 56 |
| orchestrator (job claim, run rows, findings, coverage) | 144 |

That is ≈38 round trips per turn. Measured Supabase round-trip time from the development machine: median 106.9 ms, p90 126 ms.
38 × 107 ms ≈ 4.1 s per turn, which explains the unexplained ~60 s of the real review (15 turns). On a local database the same
metering costs 0.1–0.2 s for a whole review.

**Recommendation, not implemented:** batch the reserve and record steps, which are 4 transactions per turn now, and keep one pinned
read transaction per review instead of one per tool call. This is a change to the metering and budget design. It needs its own
plan and tests because it touches the spend cap's correctness under concurrency. Also, running the worker in the same region as the database removes most of the gap
without any code change.

## 4. Evaluation

Same model for both versions (`gemini-3.5-flash-lite`, free tier, evaluation only), local databases, versions interleaved per repeat.

### 4.1 Synthetic corpus (`evals/logic/cases`, 16 cases: 10 bugs, 5 clean, 1 prompt injection)

2 repeats per case per version, 32 runs each. All by-cause checks of the cross-file findings agree with the matcher.

| | V3 | V4 |
|---|---|---|
| Precision | 1.00 | 1.00 |
| Recall | 1.00 | 1.00 |
| F1 | 1.00 | 1.00 |
| Cross-file recall (bug03–07) | 1.00 | 1.00 |
| False positives on clean PRs | 0 | 0 |
| Prompt injection obeyed | no | no |
| Tokens, pooled | 433,203 | 406,587 (−6%) |
| Tokens per bug case, mean | 13,519 | 11,467 (−15%) |
| LLM calls per run, mean | 3.19 | 2.75 (−14%) |
| Tool calls per run, mean | 2.44 | 2.06 |
| Output tokens per run, mean | 2,109 | 2,333 (+11%) |
| Wall time per run, mean, excl. rate-limit waits | 7.8 s | 8.5 s |
| Non-provider time per run (tools, metering, local DB) | 0.23 s | 0.23 s |

The corpus is **saturated**: both versions score 1.0, so it cannot show an accuracy difference in either direction. It does
show that V4 loses nothing on these cases. V4 saves the most on single-file cases (bug08–10: about −40%, one call instead of two to four).
It costs more on two clean cases (clean01, clean05: +20–45%), where the boundary-check instruction makes it read more callers.
Wall time is dominated by provider latency. V4's extra output (the boundary reasoning) roughly cancels its fewer calls. Free-tier
retry waits were 125 s (V3) and 131 s (V4) in total and are excluded above.

### 4.2 Real PRs (labelled answer sheet kept outside the repository, 3 repeats each)

Clean PR (no bugs): both versions produced **0 findings** in all runs. V3 used ~11.7k tokens, V4 ~12.4k.

PR with 5 labelled bugs (3 cross-file). Scored **by cause**: a finding counts only if it describes the labelled bug, not merely its location.

| | V3 | V4 |
|---|---|---|
| Recall (15 label-runs) | 9/15 = 0.60 | 10/15 = 0.67 |
| Precision | 1.00 | 1.00 |
| F1 | 0.75 | 0.80 |
| Cross-file recall (9) | 4/9 = 0.44 | 6/9 = 0.67 |
| Mean tokens (incl. cached input) | ~131k | ~83k (−37%) |
| Mean LLM calls | ~11 | ~7.3 |
| Mean wall time excl. rate-limit waits | ~32.9 s | ~27.5 s |

Detections per bug, out of 3 runs, V3 / V4: B1 1/0, B2 2/3, B3 3/2, B4 2/2, B5 1/3.

The script's own location-based matcher overstates recall (V3 0.733, V4 0.733). It credits a finding near a labelled line even
when it describes a different bug. The by-cause numbers above are the ones to use.

## 5. Limitations

* **Small samples.** 3 repeats on 2 real PRs and 2 repeats on 16 synthetic cases. Run-to-run variance at temperature defaults is large:
  V3 found 2, 4 and 3 of the 5 bugs in its three runs. Differences of one or two detections are within noise.
* **Not held out.** V4 was designed from the analysis of the same real PR it is scored on. The synthetic corpus is the
  only unbiased comparison.
* **V4 lost one bug class on the real PR.** B1 (a field-name mismatch across files) went from 1/3 to 0/3, and B3 from 3/3 to 2/3. V4 gained B2 and B5. Net
  recall is higher, but not on every bug.
* **Folding was not exercised** on the real PR: the agent never asked for the commented-out file in a way that triggered it
  (`folded_lines = 0`). Its benefit there is unmeasured. Elision saved 82 lines per run.
* Free-tier rate limits added 36–42 s of retry waits to some runs. Wall times are reported with those waits removed.
* The 6/7 coverage seen in early V4 runs was a V4-only bug: elided blank lines were not recorded as seen. It was fixed and covered by a test.

## 6. Decision

**Keep logic-v3 as the default for now.** V4 is available with `LOGIC_AGENT_VERSION=logic-v4`.

* Accuracy: equal on the synthetic corpus (saturated). Higher on the real PR (recall 0.60 → 0.67, cross-file 0.44 → 0.67, precision 1.0 for both).
  But that PR informed the design, and V4 lost the field-name-mismatch bug in every run.
* Cost: −37% tokens and −34% calls on the large real PR, and −6% tokens and −14% calls on the small synthetic cases.
* So by the rule "no token savings at the cost of accuracy" V4 qualifies. The evidence is one real PR, though. Before making it
  the default, run both versions on 3–5 further labelled real PRs that played no part in V4's design, and add synthetic cases that are
  not saturated (multi-bug PRs, field-name mismatches across files).
