"""
Review agents (design: docs/30_Logic_Agent_Plan.md).

Layout. Shared infrastructure lives in its own packages; each agent gets its own package (from L2 on); agents never
import each other.

    core/           contracts every agent implements (Agent, AgentOutcome, RunStatus) and agent-level errors
    llm/            provider-independent LLM interface, Claude provider, scripted provider for tests, pricing
    usage/          limits, the usage guard (budget enforcement), metering of LLM calls, persistence, reports
    context/        pinned access to one pull request layer and the initial review context (L1)
    orchestration/  one review of one pull request: pins it, builds the shared context once, runs the agents in order,
                    records statuses; the only place that knows which agents exist
    <agent>/        one package per agent (logic/ in L2): its prompts, tools, output schema and reasoning loop

Rules:
  * Agents read the repository only through `context` (which goes through `app.retrieval`): never database models,
    never raw SQL. The only writes are usage and review records, in `usage.store`.
  * Repository, pull request and pins are fixed by the orchestrator, never chosen by a model.
  * Every LLM call goes through `usage.metered`, so no agent can bypass the limits.
"""
