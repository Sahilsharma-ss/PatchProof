"""
Budget of the initial review context, from the environment:

    PATCHPROOF_CONTEXT_MAX_TOKENS             12000   rendered text sent as the first message (estimated tokens)
    PATCHPROOF_CONTEXT_MAX_SYMBOLS            20      changed symbols looked up (highest risk first)
    PATCHPROOF_CONTEXT_MAX_CALLERS            15      direct callers listed per symbol
    PATCHPROOF_CONTEXT_MAX_CALLEES            10      resolved callees listed per symbol
    PATCHPROOF_CONTEXT_MAX_IMPACT_NODES       30      nearest impact nodes listed
    PATCHPROOF_CONTEXT_MAX_CHANGED_REFERENCES 10      changed references attached per symbol
    PATCHPROOF_CONTEXT_MAX_FILES              150     paths of the PR's file tree listed (so the agent need not guess paths)
    PATCHPROOF_CONTEXT_MAX_CALLER_SOURCES     8       unchanged direct callers of changed symbols shown with their source
    PATCHPROOF_CONTEXT_MAX_CALLER_LINES       60      longest caller shown whole (longer ones are listed, not shown)
    PATCHPROOF_CONTEXT_SECONDS                60      wall-clock budget for the database reads (remote databases: ~1 s per symbol)
    PATCHPROOF_CONTEXT_STATEMENT_TIMEOUT_MS   15000   per SQL statement while building
"""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from typing import Mapping

from app.agents.core.errors import ConfigurationError


@dataclass(frozen=True)
class ContextBudget:
    max_tokens: int = 12_000
    max_symbols: int = 20
    max_callers: int = 15
    max_callees: int = 10
    max_impact_nodes: int = 30
    max_changed_references: int = 10
    max_files: int = 150
    max_caller_sources: int = 8
    max_caller_lines: int = 60
    seconds: int = 60
    statement_timeout_ms: int = 15_000

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "ContextBudget":
        env = os.environ if env is None else env
        values = {}
        for name, default in asdict(cls()).items():
            key = f"PATCHPROOF_CONTEXT_{name.upper()}"
            raw = env.get(key)
            if raw is None or raw.strip() == "":
                continue
            try:
                v = int(raw)
            except ValueError:
                raise ConfigurationError(f"{key} must be an integer.")
            if v < (1 if name in ("max_tokens", "seconds", "statement_timeout_ms") else 0):
                raise ConfigurationError(f"{key} is out of range.")
            values[name] = v
        return cls(**values)

    def as_dict(self) -> dict:
        return asdict(self)
