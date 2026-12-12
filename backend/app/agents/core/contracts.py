"""
The contract between the orchestrator and an agent.

An agent is a class with a `name`, a `prompt_version` and `run(ctx) -> AgentOutcome`. It receives everything through
`AgentRunContext`: the pinned pull request, the shared initial context, a metered LLM provider (every call is checked
against the limits and recorded) and the outcomes of agents that ran before it. It never creates its own provider, database
session or repository access, so it can be run and tested alone with a scripted provider and a stub context.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any, Optional, Protocol

if TYPE_CHECKING:                                   # imported for type hints only: no runtime coupling
    from app.agents.context.builder import InitialContext
    from app.agents.context.pinned import PinnedPr
    from app.agents.usage.guard import UsageGuard
    from app.agents.usage.metered import MeteredProvider


class RunStatus(str, Enum):
    """Status of an agent run and of a review (same vocabulary, stored as text)."""
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"                         # finished within every limit
    INCOMPLETE = "INCOMPLETE"                       # stopped early for a reason other than a budget (stale snapshot, no result, ...)
    BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"           # a limit was reached; partial results are kept
    FAILED = "FAILED"                               # an error before any usable result


TERMINAL_STATUSES = frozenset({RunStatus.COMPLETED, RunStatus.INCOMPLETE, RunStatus.BUDGET_EXHAUSTED, RunStatus.FAILED})


@dataclass
class AgentOutcome:
    status: RunStatus
    reason: Optional[str] = None                    # stable code: BUDGET_EXHAUSTED reason (e.g. RUN_COST_USD), STALE_SNAPSHOT, ...
    summary: Optional[str] = None
    result: Optional[dict] = None                   # the agent's own output, JSON-serializable; partial when not COMPLETED
    error: Optional[str] = None


@dataclass
class AgentRunContext:
    review_id: Any
    run_id: Any
    pinned: "PinnedPr"
    initial_context: "InitialContext"
    llm: "MeteredProvider"
    usage: "UsageGuard"
    prior: dict[str, AgentOutcome] = field(default_factory=dict)   # outcomes of earlier agents in this review, by agent name


class Agent(Protocol):
    name: str                                       # stable upper-case id stored with every run, e.g. "LOGIC"
    prompt_version: str

    def run(self, ctx: AgentRunContext) -> AgentOutcome: ...
