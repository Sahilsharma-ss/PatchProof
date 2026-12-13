"""
Versions of the Logic Agent. A profile is everything that differs between versions: the system prompt and the behaviours of
the loop and tools that a version adds. The version name is stored with every run (agent_runs.prompt_version), so a result
can be traced to the exact behaviour that produced it.

    logic-v3   the approved baseline (docs/32), frozen: its prompt and tool behaviour are unchanged.
    logic-v4   from the first real-repository review (docs/34):
                 partial_elision   get_file_source / get_symbol_source leave out the lines the model was already shown
                                   (in the context or an earlier tool result) instead of repeating a whole range when only
                                   part of it was shown; line numbers are kept and the left-out ranges are named
                 fold_comments     long runs of commented-out code in files the pull request does not change are folded
                                   to one line naming their range (asking for exactly that range shows them); the line cap
                                   of a call counts shown lines only
                 callee_sources    the first message adds the definitions of functions the changed code calls outside the
                                   shown source (short ones whole, long ones as declaration + return / throw lines)

LOGIC_AGENT_VERSION selects the version reviews run with (default below); the evaluation scripts take --logic-version.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping, Optional

from app.agents.core.errors import ConfigurationError

from . import prompts


@dataclass(frozen=True)
class LogicProfile:
    version: str
    system_prompt: str
    partial_elision: bool = False
    fold_comments: bool = False
    callee_sources: bool = False


V3 = LogicProfile(prompts.PROMPT_VERSION, prompts.SYSTEM_PROMPT)
V4 = LogicProfile(prompts.PROMPT_VERSION_V4, prompts.SYSTEM_PROMPT_V4, partial_elision=True, fold_comments=True,
                  callee_sources=True)

PROFILES: dict[str, LogicProfile] = {p.version: p for p in (V3, V4)}
DEFAULT_VERSION = V3.version


def get_profile(version: Optional[str] = None, env: Mapping[str, str] | None = None) -> LogicProfile:
    """The named profile; without a name, LOGIC_AGENT_VERSION, else the default. An unknown name is a configuration error."""
    env = os.environ if env is None else env
    name = (version or env.get("LOGIC_AGENT_VERSION") or DEFAULT_VERSION).strip()
    p = PROFILES.get(name)
    if p is None:
        raise ConfigurationError(f"Unknown Logic Agent version '{name}'. Known: {', '.join(sorted(PROFILES))}.")
    return p
