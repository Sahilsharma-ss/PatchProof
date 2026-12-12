"""
LLM settings, from the environment (the backend's convention: os.getenv with documented defaults).

    LLM_PROVIDER      claude        claude | gemini
    LLM_MODEL         per provider  claude: claude-opus-5-5; gemini: gemini-4-hydrogen
    LLM_EFFORT        high          low | medium | high | xhigh | max (sent explicitly: Opus 5.5 would default to medium).
                                    Gemini maps it to thinkingLevel (no "max"; not every model accepts xhigh)
    LLM_MAX_TOKENS    16000         per response
    LLM_TIMEOUT_S     120           per request
    LLM_MAX_RETRIES   2             the SDK's own bounded retries with backoff (429, 5xx, connection errors)
    LLM_FALLBACK      default       server-side refusal fallback: "default" (the server picks the fallback model), a model id
                                    (e.g. claude-opus-4-8: fall back to that model only, known price) or "off".
                                    Claude only: other providers have no server-side fallback, so it defaults to (and must be) off

Credentials are not read here: the Anthropic SDK finds ANTHROPIC_API_KEY or an `ant auth login` profile itself; the Gemini
provider reads GEMINI_API_KEY and its own GEMINI_* settings (llm/gemini.py). They are never logged or stored.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Mapping, Optional

from app.agents.core.errors import ConfigurationError

EFFORTS = ("low", "medium", "high", "xhigh", "max")
FALLBACKS = ("default", "off")
DEFAULT_MODELS = {"claude": "claude-opus-5-5", "gemini": "gemini-4-hydrogen"}
_MODEL_ID = re.compile(r"^[a-z0-9][a-z0-9.\-]{2,63}$")


@dataclass(frozen=True)
class LLMSettings:
    provider: str = "claude"
    model: str = "claude-opus-5-5"
    effort: str = "high"
    max_tokens: int = 16000
    timeout_s: float = 120.0
    max_retries: int = 2
    fallback: str = "default"

    @property
    def fallback_models(self) -> Optional[tuple]:
        """None: no fallback; (): the server chooses; (model,): that model only. Used to price the worst case."""
        if self.fallback == "off":
            return None
        return () if self.fallback == "default" else (self.fallback,)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "LLMSettings":
        env = os.environ if env is None else env
        d = cls()

        def num(name, default, kind, lo, hi):
            raw = env.get(name)
            if raw is None or raw.strip() == "":
                return default
            try:
                value = kind(raw)
            except ValueError:
                raise ConfigurationError(f"{name} must be a number.")
            if not lo <= value <= hi:
                raise ConfigurationError(f"{name} must be between {lo} and {hi}.")
            return value

        provider = (env.get("LLM_PROVIDER") or d.provider).strip().lower()
        if not provider:
            raise ConfigurationError("LLM_PROVIDER must not be empty.")
        effort = env.get("LLM_EFFORT", d.effort).strip().lower()
        if effort not in EFFORTS:
            raise ConfigurationError(f"LLM_EFFORT must be one of {', '.join(EFFORTS)}.")
        if provider == "gemini" and effort == "max":
            raise ConfigurationError("LLM_EFFORT=max has no Gemini thinking level; use low, medium, high or xhigh.")
        default_fallback = d.fallback if provider == "claude" else "off"
        fallback = (env.get("LLM_FALLBACK") or default_fallback).strip().lower()
        if fallback not in FALLBACKS and not _MODEL_ID.match(fallback):
            raise ConfigurationError("LLM_FALLBACK must be 'default', 'off' or a model id.")
        if provider != "claude" and fallback != "off":
            raise ConfigurationError(f"LLM_FALLBACK is Claude's server-side refusal fallback; with LLM_PROVIDER={provider} "
                                     "it must be 'off' or unset.")
        model = (env.get("LLM_MODEL") or DEFAULT_MODELS.get(provider, d.model)).strip()
        if not model:
            raise ConfigurationError("LLM_MODEL must not be empty.")
        return cls(provider=provider, model=model, effort=effort,
                   max_tokens=num("LLM_MAX_TOKENS", d.max_tokens, int, 1024, 128_000),
                   timeout_s=num("LLM_TIMEOUT_S", d.timeout_s, float, 5, 3600),
                   max_retries=num("LLM_MAX_RETRIES", d.max_retries, int, 0, 10),
                   fallback=fallback)
