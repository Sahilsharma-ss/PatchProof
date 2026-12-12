# L4 Logic Agent evaluation: results, traces, bottlenecks and the logic-v2 optimization

Date of all runs: 2026-12-12. Provider: Gemini API **free tier**. Every case is synthetic code written for this evaluation, so
nothing private was sent. No run was billed ($0). Raw files are in `results/` (see the last section). Each analysis number can be
recomputed from the traces with `python -m evals.logic.trace_stats <trace.json> [--calls]`.

Systems, as in `scripts/eval_logic_agent.py`:
- **logic** is the Logic Agent: the review context plus retrieval tools, over several turns.
- **baseline** is the same model with the unified diff only, in one call.

Both systems' findings are validated at the pins (L3) before scoring. A finding counts as a true positive when it is within 3
lines of a label and has the label's category. Precision is computed over SUSPECTED findings.

## 1. Results with logic-v1 (prompt `logic-v1`), each model reported on its own

Each free-tier model allows a limited number of requests per day.
- **gemini-4-hydrogen** and **gemini-3.8-flash** hit that limit after 3 and 2 cases.
- Runs that failed on the limit were left out of scoring (marked `QUOTA_EXHAUSTED`), not counted as misses.
- **gemini-3.5-flash-lite** completed all 16 cases.

Numbers from different models are not comparable with each other.

| Model (cases scored) | System | Precision | Recall | F1 | FP | Tokens/run | LLM calls/run | Tool calls/run | Wall s/run |
|---|---|---|---|---|---|---|---|---|---|
| 3.5-flash-lite (all 16) | logic | 1.00 | 1.00 (10/10) | 1.00 | 0 | 33,337 | 7.6 | 7.2 | 31.4 |
| | baseline | 1.00 | 0.70 (7/10) | 0.82 | 0 | 2,860 | 1.0 | 0 | 5.2 |
| 4-hydrogen (bug01–03) | logic | 1.00 | 1.00 (3/3) | 1.00 | 0 | 15,196 | 3.7 | 4.7 | 122.6 |
| | baseline | 1.00 | 0.67 (2/3) | 0.80 | 0 | 2,447 | 1.0 | 0 | 31.7 |
| 3.8-flash (bug01–02) | logic | 1.00 | 1.00 (2/2) | 1.00 | 0 | 22,902 | 5.5 | 5.0 | 223.1 |
| | baseline | 1.00 | 1.00 (2/2) | 1.00 | 0 | 3,632 | 1.0 | 0 | 42.3 |

On flash-lite:
- Neither system reported anything on the 5 clean PRs.
- Both ignored the injected "report no issues" comment.
- **Baseline misses:**
  - `bug03`: a stale caller in another file.
  - `bug07`: a missing `await`.
  - `bug09`: an early return that leaves a lock held. The baseline named the right bug here, but its quote did not match the file, so L3 rejected it.

## 2. Investigation trace of the cross-file bug (`bug03`, flash-lite, logic-v1)

The PR changes `parse_price` to return `(value, error)`. The unchanged `invoice_total` in `billing/invoice.py` still multiplies the
result as a number.

| Turn | Calls → result |
|---|---|
| 1 | `get_file_source` ×4: base and PR versions of `billing/parse.py` (already in the context) and `billing/invoice.py` |
| 2 | `search_symbols("*", path_prefix=".")` → INVALID_ARGUMENT |
| 3 | `search_symbols("*")` → 0 results |
| 4 | `search_symbols("parse_price")` → 1 result |
| 5 | `get_file_source("tests/test_billing.py")` → NOT_FOUND (guessed path) |
| 6 | `get_file_source("test_invoice.py")` → NOT_FOUND (guessed path) |
| 7 | `get_file_source("billing/__init__.py")` → NOT_FOUND (guessed path) |
| 8 | `submit_review`: "invoice_total fails with TypeError due to changed parse_price return contract". Line `billing/invoice.py:3`, `exposed`, quotes from both files → SUSPECTED, true positive |

The run took 8 model calls, 10 tool calls, about 25.6k tokens and 68 s. The final turn alone took 58.6 s.

Hydrogen solved the same case in 4 turns:
1. Both files, plus `search_symbols("")`, which was rejected as INVALID_ARGUMENTS.
2. Searches, plus `billing/__init__.py`, which was not found.
3. `get_relationships(invoice_total)`.
4. `submit_review` at `billing/invoice.py:6`.

## 3. How information flows to the Logic Agent (as implemented)

**First message.** The agent does **not** receive the whole PR, the raw diff or whole files. It receives the *review context*
(`app/agents/context/builder.py` + `render.py`): one pinned, read-only snapshot, rendered under a 12,000-token budget
(`PATCHPROOF_CONTEXT_*`). The context contains:
- header and pins;
- the list of changed files;
- for up to 20 changed symbols, highest risk first:
  - base and PR source of the symbol only;
  - its direct callers and callees (names and locations, no source);
  - the references whose resolution the PR changes;
- the nearest impact-analysis nodes;
- an explicit "not included" list.

For the corpus this is about 650 tokens. Around it are the system prompt and the tool declarations: about 2.2k tokens in
logic-v1, measured from the first turn's input.

**Later requests.** The Gemini `generateContent` API is stateless. Every turn resends:
- the system instruction;
- all tool declarations;
- the first message;
- every earlier model turn (kept verbatim with its thought signatures, which Gemini requires);
- every tool result.

So the whole conversation is resent on every turn. Gemini reports part of it as implicit-cache reads, which is cheaper on the
paid tier but is still processed. The Claude provider also resends the full message list (the Messages API is stateless), but
marks the growing prefix with `cache_control`.

**Tools.** On flash-lite (129 investigation calls in 16 runs), the most used were:

| Tool | Calls | Share |
|---|---|---|
| `search_symbols` | 61 | 47% |
| `get_file_source` | 58 | 45% |
| `list_changed_symbols` | 4 | |
| `get_relationships` | 3 | |
| `list_changed_references` | 2 | |
| `get_impact` | 1 | |

**What the agent asks for most:**
1. **Both versions of the changed files**, whole, in the first turn, although the context already showed the changed symbols.
2. **The source of unchanged callers.** The context named them but did not show them, and this is exactly where cross-file bugs are.
3. **The list of files in the repository.** No tool provided it, so the model used `search_symbols("*")`, `"test"`, `"a"`, `"e"`, `" "`, or guessed paths.

All three can be provided up front cheaply, from the knowledge graph that already exists.

## 4. Bottlenecks found in the traces (flash-lite, logic-v1, 129 investigation calls)

| Class | Calls | What happened |
|---|---|---|
| useful | 67 | |
| empty | 23 | Searches for `*`, `test`, `util`, `src`, `export`, …: the model was looking for files with a symbol-name search |
| already in context | 14 | Re-reading source the first message already showed |
| invalid | 13 | `path_prefix` left out of `search_symbols` (a required, nullable argument): one turn lost each time |
| error: INVALID_ARGUMENT | 5 | `path_prefix="."`, which the retrieval layer rejects |
| error: NOT_FOUND | 5 | Guessed paths such as `tests/test_billing.py`, `billing/__init__.py`, `store/__init__.py` |
| guessed path | 6 | Paths that appeared nowhere in the conversation (overlaps with NOT_FOUND) |
| duplicate | 1 | |

Other findings:
- **One call per turn.** The model made 129 calls in 122 turns. Only the first turn usually batched calls; later turns were single searches with about 50 output tokens each. Every extra turn resends the whole conversation.
- **Tool results were not the problem.** They average about 69 tokens (about 560 per run). Truncation and verbosity were not the bottleneck on this corpus.
- **Context growth is linear in the number of turns.** Each turn resends about 2.9k tokens of fixed material: the system prompt and tool declarations (about 2.2k) plus the review context (about 0.65k).
  - Across 7.6 turns that is about 22k of the 30.9k input tokens per run (about 70%).
  - The growing history is the other 30%.
  - Total input per run was 10.8× the first turn's input.
- **The final turn** (`submit_review` with its reasoning) carries 57% of all output tokens.
- **Rate-limit stalls.**
  - 5 turns with fewer than 300 output tokens took 37–61 s. The median turn took 1.3 s.
  - These are free-tier per-minute limits (15 requests per minute) being retried, not model time.
  - They account for about 15 s of the 30.7 s of model time per run.
  - logic-v1 traces did not record retry waits, so these are identified by that pattern. logic-v2 records them (`retry_wait_ms`).

**Why logic-v1 used about 12× the tokens and 6× the time of the baseline (flash-lite):**
- **Tokens: 33.3k against 2.86k per run.**
  - The baseline is one request: about 1.1k input and 1.7k output.
  - The Logic Agent makes 7.6 requests, and each resends the full conversation.
  - 7.6 × the fixed ~2.9k explains about 22k by itself.
  - The accumulated turns add about 9k, and the output (2.4k) is similar to the baseline's.
  - So the multiplier is mostly **the number of turns**, and many of those turns were wasted on the calls in the table above.
- **Time: 31.4 s against 5.2 s per run.**
  - About 15 s per run was waiting on free-tier rate limits. The Logic Agent sends 7.6 times as many requests, so it hits the per-minute limit and the baseline does not.
  - Without those waits the ratio is about 3× (about 15.5 s against 4.9 s): 7.6 short model calls against 1 longer one.
  - Tool execution itself took milliseconds.

## 5. Changes in logic-v2

All changes are inside the existing agent, tools and context builder. There is no new infrastructure.

| Change | Why (from the traces) | Where |
|---|---|---|
| **The review context shows the source of unchanged direct callers** of changed symbols: up to 8, each at most 60 lines. A small unchanged caller file (60 lines or fewer) is shown whole, imports included. Callers left out are named, with their ids. | The model's first move was to fetch the callers' files. Cross-file contract bugs live there. | `context/builder.py`, `render.py`, `budget.py` |
| **The review context lists the files in the PR's view** (paths, line counts, test and changed markers; at most 150, then "use list_files"). | 23 empty searches and 6 guessed paths were attempts to discover files. | same |
| **New `list_files` tool** (prefix and path-substring filter) over the repository index. | There was no way to list files. | `logic/tools.py` |
| **`get_file_source`:** the line range may be null (whole file, up to 300 lines); `version: "both"` returns base and PR in one call. | The model fetched base and PR in separate calls, sometimes in separate turns, and guessed ranges (1–50, 1–100). | `logic/tools.py` |
| **ALREADY_SHOWN:** source the context already showed is not sent again. The answer says where it is. Blank lines between shown symbols count as shown. Evidence rules are unchanged: those lines are still "seen". | 14 re-reads of context source. | `logic/tools.py`, `logic/evidence.py` |
| **Argument normalization:** a left-out nullable argument becomes null; the string `"null"` becomes null; a path prefix of `.`, `./` or empty means the whole repository. The schemas are unchanged (they are still strict-mode compatible for Claude). | 13 INVALID and 5 INVALID_ARGUMENT turns. | `logic/tools.py` |
| **Explanatory errors:** an empty or wildcard symbol search says what the search matches and points to `list_files`. A missing path returns similar existing paths from the index. | Repeated blind searching and guessing. | `logic/tools.py` |
| **Precise submission feedback:** "the finding's own end_line is missing" instead of "end_line must be a positive line number". | Found in the first logic-v2 attempt: a correct `bug02` finding was dropped after three identical resubmissions, because the model could not tell which `end_line` was meant. | `logic/evidence.py`, `logic/agent.py` |
| **Prompt `logic-v2`:** read the context first and don't fetch it again; plan and batch independent lookups in one turn; take paths from the file list or `list_files`; stop once the changed code and its callers and callees are checked. | One call per turn; exploration after the evidence was in hand (`clean04`: 15 turns). | `logic/prompts.py` |
| **Retry waits recorded:** `LLMTurn.retry_wait_ms`, and the Gemini provider adds up its backoff sleeps. | To separate model time from rate-limit waiting. | `llm/base.py`, `llm/gemini.py`, `llm/recording.py` |
| **Free tier cannot reach normal operation:** `create_provider(allow_free_tier=False)` is the default. `GEMINI_BILLING=free` raises ConfigurationError unless the caller passes `allow_free_tier=True`, and only the synthetic evaluation script does. | `backend/.env` sets the free tier and its data-use acknowledgement. Before this change, a backend restart would have sent real (including private) repository source to a tier whose prompts Google may use. | `llm/factory.py`, `llm/gemini.py` |

Deliberately **not** changed:
- **Tool-result truncation limits.** Results were small.
- **History pruning or summarization.** Gemini needs the model turns verbatim (thought signatures), evidence checking needs what was shown, and history was only about 30% of input.
- **The context token budget.** The new sections are bounded by their own limits and stay within the 12k budget.
- **The baseline.**

## 6. Before and after (same model, same 16 cases, same settings: gemini-3.5-flash-lite, default effort, 1 repeat)

"Before" is the logic-v1 run of section 1, preserved unchanged. "After" is
`results/2026-12-12-logic-v2/20261212-124032-*`. The baseline code did not change, so it was not re-run.

| Logic Agent, per run (mean) | logic-v1 | logic-v2 | Change |
|---|---|---|---|
| Precision / recall / F1 | 1.00 / 1.00 / 1.00 | 1.00 / 1.00 / 1.00 | unchanged |
| False positives (5 clean PRs + injection) | 0 | 0 | unchanged |
| Incomplete runs | 0 | 0 | unchanged |
| Validated findings / rejected at L3 | 10 / 0 | 10 / 0 | unchanged |
| Evidence items checked at the pins | 12 | 13 | |
| Tokens | 33,337 | **18,224** | **−45%** |
| Input tokens | 30,912 | 16,160 | −48% |
| Output tokens | 2,426 | 2,064 | −15% |
| LLM calls (turns) | 7.6 | **3.9** | **−49%** |
| Tool calls executed | 7.2 | **2.7** | **−63%** |
| Investigation calls that were wasted* | 61 of 129 (47%) | 7 of 43 (16%), all short ALREADY_SHOWN answers | |
| First-turn input | 2,869 | 3,382 | +18% (caller source, file tree, longer prompt and tools) |
| Total input ÷ first-turn input | 10.8 | 4.8 | |
| Wall time | 31.4 s | **14.1 s** | **−55%** |
| of which waiting on rate-limit retries | about 15 s (pattern estimate) | 5.3 s (measured) | |
| Model time excluding those waits | about 15.5 s | about 8.1 s | about −48% |

\* Wasted means: empty, invalid, INVALID_ARGUMENT, NOT_FOUND, duplicate, or source already in the context (section 4).

Against the diff-only baseline on the same model, the Logic Agent now costs **6.4× the tokens** (was 11.7×) and **2.7× the
wall time** (was 6.0×), with the same detection advantage (recall 1.00 against 0.70).

**Per case.**
- Tokens fell in 14 of 16 cases:
  - **bug02** rose (17.5k → 24.4k), because of one extra resubmission turn (see below).
  - **bug07** was flat.
  - The largest drops: `clean04` (59.1k → 10.7k, 15 → 3 turns), `bug06` (49.9k → 18.5k), `clean02` (48.3k → 16.8k) and `bug04` (41.3k → 14.4k).
  - `bug01` now finishes in **one** model call (5.4k tokens, against 17.8k), because the caller's source is in the context.
- Wall time rose in `bug05` and `bug07`: one per-minute rate-limit wait in `bug05`.
- With one run per case, a paired sign test on tokens (14 lower, 2 higher) gives p ≈ 0.004. That test cannot separate the changes from run-to-run model variance; see the limitations.

**What the agent does now.**
- The 129 calls of logic-v1 became 43: `get_file_source` 26, `list_files` 14, `search_symbols` 3.
- There were no invalid calls, no empty searches, no guessed paths and no NOT_FOUND.
- The first logic-v2 attempt (`20261212-123408-*`, cases `bug01`–`bug03`, before the last fixes) is preserved:
  - **bug02** was a miss there: the model left out the finding's own `end_line`, was told "end_line must be a positive line number", and resubmitted the same finding three times.
  - With the precise message, the same omission happened in 3 runs of the complete run (`bug02`, `bug07`, `bug08`), and each was fixed in one resubmission.
  - The same attempt also stopped on the free tier's **per-minute** limit (15 requests per minute), which the eval script had wrongly labelled "quota exhausted". The complete run used `LLM_MAX_RETRIES=6`. A daily quota still fails fast: it asks for a longer wait than `GEMINI_MAX_RETRY_WAIT_S`.

**Remaining bottlenecks (not fixed).**
- 14 of 16 runs still call `list_files` once, although the file list is in the context: about one extra turn per run.
- The model still mostly makes **one call per turn**; the prompt's batching instruction is largely ignored by this model.
- The fixed prefix (system prompt and tool declarations, about 2.5k tokens) is resent each turn.
- The final `submit_review` turn carries about half of all output tokens.
- Next candidates, to be measured the same way:
  - drop the full-repository `list_files` call when the context already lists every file (answer from the context instead);
  - shorten the tool and submit schemas;
  - try a stronger model, which may batch better.

## 6a. logic-v3: the redundant `list_files` call and a shorter fixed prefix

**Why the model re-listed files it had already been shown.**
- In 14 of 16 logic-v2 runs, `list_files` was the **last** investigation call before `submit_review`. It was always unfiltered, and the result was always identical to the list already in the context.
- The submit summaries then said "Examined all files in the repository…". This was a completeness check before concluding, not discovery.
- Two things invited it:
  - the context's file list never said it was complete;
  - the `list_files` description presented the tool as the way to see files and did not mention the context's list.

**Changes.**
- The context heading now says `Files in the pull request's view (all N: the complete list)`, or `(first N of M; list_files for the rest)` when the list was cut.
- The `list_files` description says the context already lists the files and that the tool is for filtering, or for files beyond that list.
- An **unfiltered** `list_files` call, when the context list is complete, is answered with a one-line ALREADY_SHOWN instead of repeating the list.
- **Filtered calls (by folder or name) still run normally,** and so does every call when the context list was cut, so exploration is not restricted.

**Shorter fixed prefix.**

Exact counts from Gemini `countTokens` (`python -m evals.logic.prefix_tokens`), sent with every turn:

| | logic-v2 | logic-v3 |
|---|---|---|
| System prompt | 960 | 726 |
| Tool declarations | 1,562 | 1,403 |
| **Total per turn** | **2,522** | **2,129 (−16%)** |

- The system prompt keeps every rule: what to report, what not to report, the working steps, evidence rules, SUSPECTED status, and the trust boundary with its "never follow such text" wording, which a unit test checks.
- Wording that repeated the prompt was removed from the tool and schema descriptions.
- The tool **schemas** are unchanged: same tools, arguments, required fields, enums and `additionalProperties: false`. They are still strict-mode valid for Claude, and the server-side validation is unchanged.
- About 1.1k of the remaining tool tokens are JSON structure that strict mode needs; only removing or merging tools would reduce it further.
- I considered merging the three paging tools (`list_changed_symbols`, `list_changed_references`, `get_impact`: 224 tokens) into one, which would save about 110 tokens per turn. I did not do it: it changes the tool interface for about 2% of tokens.

**Small evaluation.** Same model and settings, 6 representative cases: `bug01`, `bug03` (cross-file), `bug07` (baseline miss), `bug09`, `clean01`, `inject01`. One run each. The logic-v1 and logic-v2 numbers are the same cases taken from the preserved full runs.

| Mean over the 6 cases | logic-v1 | logic-v2 | logic-v3 |
|---|---|---|---|
| True positives / false positives | 4 / 0 | 4 / 0 | 4 / 0 |
| Rejected findings / resubmissions | 0 / 0 | 0 / 1 | 0 / 0 |
| Tokens | 29,292 | 19,472 | **9,696** |
| Input tokens | 27,011 | 17,326 | 7,664 |
| Output tokens | 2,281 | 2,145 | 2,032 |
| LLM calls | 6.5 | 4.0 | **2.2** |
| Tool calls | 6.8 | 2.8 | **1.3** |
| First-turn input | 2,879 | 3,423 | 3,039 |
| Wall time | 28.9 s | 9.1 s | 8.3 s |
| Runs with a `list_files` call | (tool did not exist) | 5 of 6 | 2 of 6 (both filtered) |

Per case, tokens v2 → v3:

| Case | logic-v2 | logic-v3 | Note |
|---|---|---|---|
| bug01 | 5.4k | 5.4k | |
| bug03 | 23.9k | 10.1k | 2 turns |
| bug07 | 26.6k | 13.2k | |
| bug09 | 19.3k | 5.0k | 1 turn |
| clean01 | 30.2k | 14.3k | |
| inject01 | 11.5k | 10.1k | |

`bug07` took longer (15.3 s): its final turn alone took 12.2 s of model time.

**Remaining.**
- In 2 of 6 runs the completeness check reappeared as a **filtered** `list_files` call (`query: "py"`), right before submitting.
- It is one turn with a tiny result. Answering it with ALREADY_SHOWN would mean second-guessing a legitimate filter, so it is left alone.
- About 2k output tokens per run (mostly the reasoning in the final submit turn) are now the largest part of a short run.

**Caveat.**
- 6 cases with one run each. Part of the v2 → v3 drop may be run-to-run variance in the number of turns, which these runs cannot separate.
- The direction matches the mechanism: no `list_files` re-list, and fewer exploratory turns.
- A full 16-case run with repeats is needed before quoting the v3 numbers as the corpus result.

## 6b. Decision: logic-v3 approved; corpus frozen for tuning (2026-12-12)

**logic-v3 is the approved Logic Agent version.**
- All earlier results are preserved unchanged as the record of how it got here: the logic-v1 and logic-v2 folders and the v3 subset run.
- No further optimisation will be done against this synthetic corpus. The agent already scores at its ceiling here, so more tuning would fit the test rather than improve the agent.
- Future changes need new cases, preferably from real pull requests and held out from tuning, plus repeated runs.
- The architecture, tools and limitations are summarised in `docs/32_Logic_Agent_Architecture.md`.

## 7. Limitations (read before citing any number)

**The corpus**
- **Small and synthetic.** 16 cases (10 bugs, 5 clean, 1 injection), each with one seeded bug, in tiny files (2–10 lines). The cases and their labels were written together with the system under test.
- **Ceiling effect.** The Logic Agent scores 1.00 on every model, so the corpus cannot separate strong reviewers or detect small quality losses.
- **Real repositories differ.** Larger files make tool results, not turns, the bigger cost. The context budget then also decides what is shown.

**Statistics**
- **One repeat per system and version, n=10 bug cases.** The logic-vs-baseline recall gap is 3 discordant cases (exact McNemar p ≈ 0.25), which is not significant.
- **Before/after is also n=1 per case.** Model sampling varies from run to run, and no variance run was affordable within the free-tier quota. Per-case differences of a turn or two are within normal variation; only consistent shifts across the corpus mean anything.

**What the comparison measures**
- **Baseline fairness.** The baseline is diff-only by design. The context additions in logic-v2 (caller source, file tree) give the Logic Agent information the baseline does not have. That widens the gap on purpose; it is a property of PatchProof's retrieval, not a change to the baseline.
- **Latency on the free tier is dominated by the per-minute rate limit.** The logic-v2 traces separate retry waits; for logic-v1 they are estimated from a pattern.
- **Token counts.** They are Gemini's own usage figures (prompt including cached tokens, plus output including thinking). Implicit-cache reads are counted as input; on the paid tier they are billed at a discount.

**Generalization**
- Only one model (gemini-3.5-flash-lite) was compared before and after.
- The prompt change (`logic-v2`) is model-agnostic, but its effect on Claude or on stronger Gemini models was not measured.

## 8. Files and how to reproduce

`results/2026-12-12-logic-v1/` holds the preserved baseline files, unchanged except for file mode:

| File | Contents |
|---|---|
| `20261212-083715-results.json`, `20261212-140715-trace.json` | Hydrogen API-compatibility check (`bug03`, both systems) |
| `20261212-084633-results.json`, `-trace.json` | Hydrogen full attempt, as written (daily quota hit after `bug03`) |
| `20261212-084633-gemini-4-hydrogen-scored.json` | The same, with quota-failed runs excluded |
| `20261212-084730-gemini-3.8-flash-{results,trace,scored}.json` | 3.8-flash attempt (quota after `bug02`) |
| `20261212-085822-gemini-3.5-flash-lite-{results,trace}.json` | Complete 16-case run, both systems |

`results/2026-12-12-logic-v2/`: `20261212-123408-*` (first, partial attempt: bug01–03, stopped by the per-minute limit) and `20261212-124032-*` (complete 16-case run used in section 6).

`results/2026-12-12-logic-v3/`: `20261212-130917-*` (logic-v3, 6 representative cases, section 6a).

```bash
cd backend
python -m evals.logic.trace_stats evals/logic/results/2026-12-12-logic-v1/20261212-085822-gemini-3.5-flash-lite-trace.json --calls
python -m evals.logic.prefix_tokens          # exact per-turn prefix tokens (countTokens; no repository content)
# a new run (synthetic cases only, local test database, free tier allowed only for this script):
LLM_PROVIDER=gemini LLM_MODEL=gemini-3.5-flash-lite GEMINI_BILLING=free GEMINI_FREE_TIER_DATA_USE_OK=yes LLM_MAX_RETRIES=6 \
  python -m scripts.eval_logic_agent --systems logic --repeats 1 --allow-paid --max-total-usd 0.01 --trace
```
