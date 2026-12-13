# 32. Logic Agent: final architecture (logic-v3)

Status: **logic-v3 approved, 2026-12-12.** This document describes the code on `feature/schema-v2` at that point.
- Plan and design: [30_Logic_Agent_Plan.md](30_Logic_Agent_Plan.md).
- Evaluation numbers, traces and their limits: [`backend/evals/logic/RESULTS.md`](../backend/evals/logic/RESULTS.md).

The Logic Agent finds logic and control-flow bugs that a pull request introduces or exposes, and supports every finding with evidence.

**What it reports**
- Every finding is **SUSPECTED**: nothing has been executed yet, because the sandbox does not exist.
- A finding is stored only after two independent checks against the repository.

**Scope.** It is one agent. Security and test agents, patch generation and sandbox execution are not built.

---

## 1. Layers

| Layer | Module | Responsibility |
|---|---|---|
| L0 Contract | `app/agents/core/contracts.py` | `Agent` protocol (`name`, `prompt_version`, `run(ctx) -> AgentOutcome`), `AgentRunContext`, `RunStatus` |
| Orchestration | `app/agents/orchestration/review.py`, `registry.py` | Review lifecycle; pins the PR once; builds the context once; runs agents in order; decides statuses |
| L1 Context | `app/agents/context/` (`pinned.py`, `builder.py`, `render.py`, `budget.py`) | Pinned read-only access; the shared initial context under a token budget |
| L2 Agent | `app/agents/logic/` (`agent.py`, `tools.py`, `evidence.py`, `schemas.py`, `prompts.py`) | Reasoning loop, retrieval tools, first evidence check |
| L3 Findings | `app/agents/findings/` (`validate.py`, `dedupe.py`, `coverage.py`, `process.py`, `store.py`) | Second evidence check at the pins, de-duplication, coverage, storage |
| Usage | `app/agents/usage/` | Limits, metering of every LLM and tool call, ledger, reports |
| LLM | `app/agents/llm/` | Provider interface; Claude and Gemini providers; fake/scripted provider for tests; pricing |
| UI / API | `app/routes/usage.py`; frontend Review Runs, Findings and the pull request page | Read-only reports of reviews, runs, findings and usage |

**What the agent never does**
- It never opens a database session.
- It never creates an LLM provider.
- It never reads the repository except through the pinned retrieval view it is given.

So it can be run and tested alone with a scripted provider and a stub context.

---

## 2. Information flow for one review

1. **Trigger.**
   - Command line: `python -m scripts.run_review --github-repo-id … --pr N --agent logic`.
   - From code: `ReviewOrchestrator().run(access, pr_number, create_agents(["LOGIC"]))`.
   - From the PR workflow (docs/33): with `AUTO_REVIEW=1`, a READY pull request layer queues an `AGENT_REVIEW` job that the review worker (`python -m app.indexing.worker --kinds AGENT_REVIEW`) runs with trigger `WEBHOOK`. The agent is unchanged; the job adds lease-fenced publication and a cancel check.

   The review row is written first, as `PENDING`.
2. **Pin.**
   - `PinnedPr.pin(access, N)` records the head SHA and the base generation once.
   - Every later read, by the context builder, by the tools or by L3, runs in a short REPEATABLE READ, READ ONLY transaction at those pins.
   - If the pull request moves during the review, the review stops with `INCOMPLETE / STALE_SNAPSHOT` instead of mixing two versions.
3. **Initial context (L1), built once and shared by every agent.** It is read in one pinned transaction and rendered as Markdown within `ContextBudget` (12k tokens by default). It contains:
   - the changed declarations in risk order, with code before and after;
   - references that now resolve differently;
   - the impact summary;
   - the source of up to 8 unchanged direct callers of changed symbols (up to 60 lines each);
   - the pull request's file list, which says whether it is complete.

   What did not fit is named rather than dropped silently.
4. **Agent loop (L2), up to `MAX_TURNS`=40.**
   - **Each request** carries the system prompt (`logic-v3`), the 10 tool declarations and the conversation so far. `generateContent` and the Messages API are stateless, so the history is resent every turn. Thought signatures are kept.
   - **Each tool call:**
     - its arguments are normalised and validated against the schema;
     - it is executed against the pinned view and metered;
     - its result is bounded (12k characters per result, 40k per turn).
   - **Source the model already saw** is answered with a short `ALREADY_SHOWN` instead of being sent again.
   - **Close to a run or review limit** (less than 15% left), the agent asks for the result. A budget stop keeps the partial result.
5. **Submission.**
   - `submit_review` is validated against its schema.
   - Each finding's quotes are checked against `SeenSources`, the record of every block of source shown to the model. A finding that quotes code it was not shown is sent back with the exact problem.
   - The model may resubmit up to `MAX_SUBMISSIONS`=3 times.
6. **Findings (L3), independent of the agent.** The repository is read again in a fresh pinned transaction:
   - **Location:** the file exists in the layer and the cited lines are inside it.
   - **Evidence:** every quote occurs at the cited lines.
   - **Result:** failures become `REJECTED_EVIDENCE` records; the rest are de-duplicated (same path and category, overlapping lines) and stored as `SUSPECTED`.
   - **Coverage:** computed mechanically (which changed symbols' code was in front of the model), so "no findings" can be told apart from "not looked at".
7. **Reports.**
   - The API returns reviews, runs (with the tool trace), findings and usage: `/api/repositories/{id}/reviews`, `/reviews/{reviewId}` and `/findings`.
   - The frontend shows them under Review Runs and Findings, and per pull request on the pull request page.

**Trust boundary.** Text from the repository (code, comments, strings) is data. The prompt says so explicitly, and the injection case in the corpus checks it.

**Gemini free tier.**
- It is refused outside the evaluation script: the factory raises `ConfigurationError` unless `allow_free_tier=True`, which only `scripts/eval_logic_agent.py` passes.
- So normal backend operation cannot send private source under free-tier data terms.

---

## 3. Tools (all read-only, pinned to the review's head and base)

| Tool | Purpose |
|---|---|
| `get_file_source` | Lines of a file in `pr`, `base` or `both` (null range = whole file, up to 300 lines) |
| `get_symbol_source` | Source of one symbol by id, in the PR or the base |
| `search_symbols` | Symbols by name (exact / prefix / substring / fuzzy); wildcards are refused with a hint |
| `list_files` | Files of the PR's view, filtered by folder or name. An unfiltered call is answered `ALREADY_SHOWN` when the context already holds the complete list |
| `list_file_symbols` | Outline of one file: symbols with ids and line ranges |
| `get_relationships` | Resolved callers (including in unchanged files) and callees of a symbol, as of the PR |
| `list_changed_symbols` | Changed declarations, paged, for PRs larger than the context |
| `list_changed_references` | References in unchanged code that now resolve differently, paged |
| `get_impact` | Impact analysis nodes, nearest first, paged |
| `submit_review` | The final result, once: findings with category, severity, location, explanation, trigger and verbatim evidence |

**On errors.** Invalid arguments, unknown paths and empty results return short, actionable messages: similar paths on NOT_FOUND, and the expected form of the arguments. They never return a stack trace.

---

## 4. Performance history (gemini-3.5-flash-lite, free tier, synthetic L4 corpus)

| Version | Cases | Precision / recall / FP | Tokens/run | LLM calls | Tool calls | Wall s |
|---|---|---|---|---|---|---|
| logic-v1 | 16 | 1.00 / 1.00 / 0 | 33,337 | 7.6 | 7.2 | 31.4 |
| logic-v2 | 16 | 1.00 / 1.00 / 0 | 18,224 | 3.9 | 2.7 | 14.1 |
| logic-v3 (subset) | 6 | 4 TP / 0 FP (as v1, v2) | 9,696 (v2 on the same 6: 19,472) | 2.2 | 1.3 | 8.3 |
| Diff-only baseline | 16 | 1.00 / 0.70 / 0 | 2,860 | 1.0 | 0 | 5.2 |

**What changed**
- **v2:**
  - caller source and the file tree in the context;
  - `ALREADY_SHOWN` for repeated source;
  - argument normalisation;
  - wildcard and NOT_FOUND hints;
  - precise rejection feedback.
- **v3:**
  - the context says when the file list is complete;
  - an unfiltered re-list gets a one-line answer;
  - the system prompt and tool descriptions are shorter. Prefix tokens per turn went from 2,522 to 2,129 (exact `countTokens`). Every rule, argument, enum and required field is kept.

**Read the numbers with section 7 of RESULTS.md.** One repeat per case; v3 was measured on 6 cases.

---

## 5. Invoking it alone and adding future agents

**Independent invocation (verified)**
- **Registry.** `create_agents(["LOGIC"])` maps the stored name to `LogicAgent`, through `orchestration/registry.py`.
- **Orchestrator.** `ReviewOrchestrator.run(access, pr_number, agents, trigger=…)` runs any list of agents, including the Logic Agent alone.
- **Command line.** `scripts/run_review.py --agent logic` uses the same path.
- **Tests that cover this path:**
  - `tests/unit/agents/test_context_and_orchestration.py` (17 tests): order, shared context, `prior` outcomes, run and review budgets, failures, stale snapshot;
  - `tests/integration/agents/test_logic_agent_db.py`: the Logic Agent through the orchestrator against the local test database, with a scripted provider.

**Adding an agent (for example Security or Test)**
1. Write a class with `name`, `prompt_version` and `run(ctx: AgentRunContext) -> AgentOutcome`.
   - Use only `ctx.pinned`, `ctx.initial_context`, `ctx.llm` (metered) and `ctx.usage`.
   - `ctx.prior` holds the outcomes of the agents that ran before it in the same review, for example the Logic Agent's findings.
2. Register it in `AGENTS` in `orchestration/registry.py`.
3. To get L3 validation, de-duplication and coverage for free, return findings in the same `result` shape (`findings`, `rejected_findings`, `seen`). `findings/process.py` is agent-independent.
4. Limits apply per run and per review automatically, because every LLM and tool call goes through `MeteredProvider`.

**What is shared and what is per agent**

| | Shared by every agent in a review | Per agent |
|---|---|---|
| Pins | ✓ (one head SHA and base generation) | |
| Initial context | ✓ (built once; agents do not change it) | |
| Review limits | ✓ | |
| Run limits | | ✓ (its own) |
| Usage record | | ✓ (its own run row) |
| Tool trace | | ✓ (its own) |
| Status | | ✓; the review status is derived from all of them |

---

## 6. Remaining limitations

**Evaluation**
- **Not real-world evidence.** The corpus is small and synthetic (16 cases, tiny files) and the agent scores at the ceiling, so it cannot show small quality losses or rank models.
- **Frozen for tuning.** No further optimisation against this corpus: new cases from real pull requests, held out from tuning, are needed before more prompt or tool changes.
- **v3 numbers are preliminary.** They come from 6 cases with one run each. A full 16-case run with repeats is still to do and needs more free-tier quota.
- **One model.** Only gemini-3.5-flash-lite was compared across versions. The effect on Claude or stronger Gemini models is not measured.

**Behaviour**
- **Leftover completeness check.** The model sometimes runs a filtered `list_files` just before submitting. It is left alone because filters are legitimate exploration.
- **Large pull requests.** The 12k-token context and the result bounds decide what is shown. Coverage reports what was not seen, but large PRs are not evaluated.
- **No execution.** Findings remain SUSPECTED until a sandbox can confirm them.
- **Stateless history.** The provider APIs are stateless, so the whole conversation is resent every turn and turn count is the main cost driver.
  - Caching softens this. The Claude provider sets top-level `cache_control`, and Gemini caches implicitly.
  - Cached tokens are still counted as input and are billed at a discount on paid tiers.
- **No pull request text.** The PR title, description and commit messages are not stored, so the agent cannot check intent against the code.
