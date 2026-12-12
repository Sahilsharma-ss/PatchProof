"""Provider selection. A new provider registers one factory here; nothing else changes."""
from __future__ import annotations

from typing import Callable

from app.agents.core.errors import ConfigurationError

from .base import LLMProvider
from .config import LLMSettings


def _claude(settings: LLMSettings) -> LLMProvider:
    from .claude import ClaudeProvider
    return ClaudeProvider(settings)


def _gemini(settings: LLMSettings) -> LLMProvider:
    from .gemini import GeminiProvider
    return GeminiProvider(settings)


PROVIDERS: dict[str, Callable[[LLMSettings], LLMProvider]] = {"claude": _claude, "gemini": _gemini}


def create_provider(settings: LLMSettings | None = None) -> LLMProvider:
    settings = settings or LLMSettings.from_env()
    factory = PROVIDERS.get(settings.provider)
    if factory is None:
        raise ConfigurationError(f"Unknown LLM_PROVIDER '{settings.provider}'. Known: {', '.join(sorted(PROVIDERS))}.")
    return factory(settings)
