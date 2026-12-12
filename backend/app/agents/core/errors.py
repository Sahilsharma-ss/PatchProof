"""Errors that end an agent run or a review. Each carries a stable `code`, stored as the status reason."""
from __future__ import annotations


class AgentError(Exception):
    code = "AGENT_ERROR"

    def __init__(self, message: str, **details):
        super().__init__(message)
        self.message = message
        self.details = details
        self.partial: dict | None = None      # an agent may attach what it had produced before the error; the orchestrator keeps it

    def to_dict(self) -> dict:
        return {"code": self.code, "detail": self.message, **self.details}


class ConfigurationError(AgentError):
    """A setting is missing or inconsistent (unknown provider, a cost limit without a price for the model, ...)."""
    code = "CONFIGURATION_ERROR"


class StaleSnapshot(AgentError):
    """The pull request layer moved (new head, MAIN advanced, rebuild in progress) after the review pinned it."""
    code = "STALE_SNAPSHOT"


class BudgetExhausted(AgentError):
    """
    A limit would be exceeded. Raised BEFORE the call that would exceed it, so a limit is never overrun by more than
    the difference between the estimate and the actual usage of the last call that was allowed (see usage.guard).
    `scope` is run | review | repository | user; `dimension` is tokens | cost_usd | llm_calls | tool_calls | seconds.
    """
    code = "BUDGET_EXHAUSTED"

    def __init__(self, scope: str, dimension: str, *, limit, consumed, requested):
        super().__init__(f"{scope} limit on {dimension} reached (limit {limit}, consumed {consumed}, next call needs up to {requested}).",
                         scope=scope, dimension=dimension, limit=str(limit), consumed=str(consumed), requested=str(requested))
        self.scope, self.dimension = scope, dimension

    @property
    def reason(self) -> str:
        return f"{self.scope.upper()}_{self.dimension.upper()}"[:40]
