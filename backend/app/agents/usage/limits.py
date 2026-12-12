"""
Usage limits, enforced in the backend (usage.guard) before every LLM call and tool call.

Four scopes, each with the same dimensions:

    scope        what it bounds                                       window
    run          one agent's run inside one review                    the run
    review       one review of one pull request (all its agents)      the review
    repository   everything spent on one repository                   the current UTC day or month (PATCHPROOF_USAGE_WINDOW)
    user         everything spent on reviews a user triggered         same window

    dimension    tokens (input incl. cached + output) | cost_usd (estimated) | llm_calls | tool_calls | seconds (run, review only)

Every value is configurable: PATCHPROOF_LIMIT_<SCOPE>_<DIMENSION>, e.g. PATCHPROOF_LIMIT_RUN_COST_USD=1.50,
PATCHPROOF_LIMIT_REPOSITORY_TOKENS=none ("none" = unlimited). Defaults below are starting values to calibrate against
measured runs (docs/30), not measurements.
"""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Mapping, Optional

from app.agents.core.errors import ConfigurationError

DIMENSIONS = ("tokens", "cost_usd", "llm_calls", "tool_calls", "seconds")


class Scope(str, Enum):
    RUN = "run"
    REVIEW = "review"
    REPOSITORY = "repository"
    USER = "user"


@dataclass(frozen=True)
class LimitSet:
    tokens: Optional[int] = None
    cost_usd: Optional[Decimal] = None
    llm_calls: Optional[int] = None
    tool_calls: Optional[int] = None
    seconds: Optional[int] = None

    def as_dict(self) -> dict:
        return {k: (str(v) if isinstance(v, Decimal) else v) for k, v in asdict(self).items()}


DEFAULTS = {
    Scope.RUN: LimitSet(tokens=600_000, cost_usd=Decimal("3.00"), llm_calls=30, tool_calls=60, seconds=300),
    Scope.REVIEW: LimitSet(tokens=1_500_000, cost_usd=Decimal("8.00"), llm_calls=100, tool_calls=200, seconds=1_200),
    Scope.REPOSITORY: LimitSet(tokens=5_000_000, cost_usd=Decimal("25.00"), llm_calls=500, tool_calls=2_000),
    Scope.USER: LimitSet(tokens=5_000_000, cost_usd=Decimal("25.00"), llm_calls=500, tool_calls=2_000),
}
WINDOWS = ("day", "month")


@dataclass(frozen=True)
class Limits:
    run: LimitSet
    review: LimitSet
    repository: LimitSet
    user: LimitSet
    window: str = "day"

    def for_scope(self, scope: Scope) -> LimitSet:
        return getattr(self, scope.value)

    def as_dict(self) -> dict:
        return {"window": self.window, **{s.value: self.for_scope(s).as_dict() for s in Scope}}


def _parse(name: str, raw: str, dimension: str):
    raw = raw.strip().lower()
    if raw in ("none", "unlimited"):
        return None
    try:
        value = Decimal(raw) if dimension == "cost_usd" else int(raw)
    except (InvalidOperation, ValueError):
        raise ConfigurationError(f"{name} must be a positive number or 'none'.")
    if value <= 0:
        raise ConfigurationError(f"{name} must be positive (use 'none' for no limit).")
    return value


def load_limits(env: Mapping[str, str] | None = None) -> Limits:
    env = os.environ if env is None else env
    sets = {}
    for scope, default in DEFAULTS.items():
        values = {}
        for dim in DIMENSIONS:
            name = f"PATCHPROOF_LIMIT_{scope.value.upper()}_{dim.upper()}"
            if name in env and env[name].strip() != "":
                if dim == "seconds" and scope in (Scope.REPOSITORY, Scope.USER):
                    raise ConfigurationError(f"{name}: seconds apply to run and review only.")
                values[dim] = _parse(name, env[name], dim)
        sets[scope.value] = replace(default, **values)
    window = env.get("PATCHPROOF_USAGE_WINDOW", "day").strip().lower()
    if window not in WINDOWS:
        raise ConfigurationError("PATCHPROOF_USAGE_WINDOW must be 'day' or 'month'.")
    return Limits(window=window, **sets)


def window_start(window: str, now: datetime | None = None) -> datetime:
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if window == "month":
        return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return now.replace(hour=0, minute=0, second=0, microsecond=0)
