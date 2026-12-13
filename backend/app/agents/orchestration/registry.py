"""The agents a review can run, by their stored name. Later agents (L3+) register here."""
from __future__ import annotations

from typing import Callable

from app.agents.core.contracts import Agent
from app.agents.core.errors import ConfigurationError


def _logic() -> Agent:
    from app.agents.logic import LogicAgent
    return LogicAgent()                       # version: LOGIC_AGENT_VERSION, else the default (app/agents/logic/profiles.py)


def _security() -> Agent:
    from app.agents.security import SecurityAgent
    return SecurityAgent()


# Order of a review is the order of the names given to create_agents: run LOGIC before SECURITY, so the Security Agent sees
# the Logic Agent's findings (ctx.prior) and does not report them again.
AGENTS: dict[str, Callable[[], Agent]] = {"LOGIC": _logic, "SECURITY": _security}


def create_agents(names) -> list[Agent]:
    out = []
    for n in names:
        factory = AGENTS.get(n.upper())
        if factory is None:
            raise ConfigurationError(f"Unknown agent '{n}'. Known: {', '.join(sorted(AGENTS))}.")
        out.append(factory())
    return out
