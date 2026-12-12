"""The agents a review can run, by their stored name. Later agents (L3+) register here."""
from __future__ import annotations

from typing import Callable

from app.agents.core.contracts import Agent
from app.agents.core.errors import ConfigurationError


def _logic() -> Agent:
    from app.agents.logic import LogicAgent
    return LogicAgent()


AGENTS: dict[str, Callable[[], Agent]] = {"LOGIC": _logic}


def create_agents(names) -> list[Agent]:
    out = []
    for n in names:
        factory = AGENTS.get(n.upper())
        if factory is None:
            raise ConfigurationError(f"Unknown agent '{n}'. Known: {', '.join(sorted(AGENTS))}.")
        out.append(factory())
    return out
