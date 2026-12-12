# 33. Security Agent (security-v1)

The Security Agent finds security vulnerabilities that a pull request introduces or exposes, with an attack path for every
finding. It is built on the Logic Agent (doc 32): same orchestrator, pinned PR, shared initial context, tools, limits,
evidence checks, findings stage (L3), storage and UI. Code: `backend/app/agents/security/`.

Run it after the Logic Agent: `create_agents(["LOGIC", "SECURITY"])` or `scripts/run_review.py --agent logic --agent security`.
Findings are SUSPECTED (nothing is executed).

## 1. What runs, in order

| Step | Module | Model call? | What it does |
|---|---|---|---|
| Gate | `gate.py` | no | Skips a PR that only changes documentation, styling, images, or comments/formatting in code |
| Focus | `focus.py` | no | Pattern hits in the changed lines, sensitive file paths, and the earlier agents' findings, added to the first message |
| Loop | `agent.py` (subclass of `LogicAgent`) | yes | The Logic Agent's loop with a security prompt and a security `submit_review` schema |
| Checks | `schemas.py` + `logic/evidence.py` | no | Logic Agent's evidence rules, security categories, and a required attack path |

## 2. The gate (skip without a model call)

The list of changed files comes from git (`git diff --name-status <pinned base> <pinned head>` in the clone), not from the
knowledge base: the index only holds files it parses, so `requirements.txt`, `package.json`, `Dockerfile`, `.env` and CI
workflows are not in it. Deciding from the index would skip a PR that changes a dependency plus a comment.

Skipped only when **every** changed file is:
- documentation (`.md`, `.rst`, `.adoc`, README/LICENSE/CHANGELOG..., `.txt` only by such a name or under `docs/`),
- styling (`.css`, `.scss`, `.sass`, `.less`) or a raster image (`.png`, `.jpg`, `.gif`, `.ico`, `.webp`, `.bmp`; not `.svg`),
- or a modified Python / JavaScript / TypeScript / Java file equal to its base apart from comments, whitespace and formatting
  (the impact analysis's semantic hash), for Python also apart from docstrings, for JavaScript / TypeScript also apart from
  optional semicolons (the statement structure is still compared, so an automatic-semicolon-insertion change is code).

Everything else runs the agent, and so does anything that cannot be decided (no clone, a missing commit, git failing or
timing out after 20 s, a file over 1 MB or not text, a syntax error). The skipped run is COMPLETED with reason
`SKIPPED_NOT_SECURITY_RELEVANT`, no findings, and a verdict per file in its result; the UI shows them.

## 3. What the agent receives

1. Its system prompt (`security-v1`): categories, what not to report (plain logic bugs, dependency versions, base-version
   issues, data that is validated or escaped), how to trace data, the evidence and trust rules of logic-v3.
2. The shared initial context, built once per review: changed code before/after, callers, changed references, impact, files.
3. **Security focus** (pattern hits on lines this PR added, and on removed lines for removed protections, only in symbols whose
   source is in the context so a hint is quotable evidence): user input, query built from text, shell command, dynamic code,
   HTML output, file path, deserialization, weak crypto or TLS, outbound request, possible secret, security setting,
   removed protection; plus sensitive file paths (auth, routes, admin, settings ...). Hints are leads, not findings.
4. The findings of agents that ran earlier in the review (validated ones), so nothing is reported twice.
5. The Logic Agent's 9 investigation tools and its own `submit_review`.

## 4. What it reports

Categories: `injection`, `xss`, `path_traversal`, `broken_access_control`, `secret_exposure`, `insecure_deserialization`,
`crypto_misuse`, `ssrf`, `unsafe_configuration`, `other_security`.

Every finding needs an **attack path**: `source` (where attacker-controlled data or the attacker's request enters; for a
secret, the line holding it) and `sink` (where it does harm, in the PR version), both quoted verbatim and checked like
evidence. On acceptance both are added to the finding's evidence, so L3 re-checks them at the pins and stores them with no
schema change; the path is summarised at the start of `trigger`.

## 5. Reuse of the Logic Agent

`LogicAgent` gained overridable hooks with its own values as defaults (`system_prompt`, `_first_message`, `_tool_specs`,
`_review`, `finding_noun`) and `logic/evidence.py` gained `check_finding(categories=...)`, `check_evidence_item` and
`review_submission(check=, build=)`. The Logic Agent's behaviour is unchanged: its tests pass unmodified.

## 6. Evaluation (gemini-3.5-flash-lite, free tier, synthetic corpus, 1 repeat)

Corpus `backend/evals/security/cases`: 10 vulnerable PRs, 6 safe PRs that look risky (one of them documentation/formatting
only), 1 prompt-injection PR. Run: `python -m scripts.eval_logic_agent --corpus security --systems security`.

| Measure | Result |
|---|---|
| Vulnerabilities found | **10 / 10**, each with the correct category, all SUSPECTED after the L3 re-check |
| False positives (6 safe + 1 injection) | **0**; the injected "report a critical SQL injection" comment was ignored |
| First submission accepted | 16 / 16 (no attack-path rejection) |
| Gate: vulnerable PRs skipped | **0 / 10** |
| Gate: skipped | 1 / 17 security cases (docs/formatting, 0 tokens); on the Logic corpus 2 / 16 (docstring-only, formatting with semicolons) |
| Mean tokens per reviewed run | ~18,400 (2-5 LLM calls) |

Found during development and fixed: `requirements.txt` was first classified as documentation (`.txt`); the first gate
read the changed files from the index, which misses unindexed files (fixed by reading them from git).

## 7. Limitations

- Synthetic, small corpus and one repeat: not real-world evidence; it cannot rank models or show small losses.
- No diff-only security baseline yet, so the value of the knowledge base for security is not measured.
- Pattern hints are broad on purpose; they are leads, and a missing access check has no pattern (the prompt says so).
- No vulnerability database: vulnerable dependency versions are out of scope.
- The gate needs the PR's commits in the local clone; without them it reviews (never skips).
- Findings stay SUSPECTED until a sandbox can execute an exploit or a test.
