"""Provider selection. A new provider registers one factory here; nothing else changes."""
from __future__ import annotations

from typing import Callable

from app.agents.core.errors import ConfigurationError

from .base import LLMProvider
from .config import LLMSettings


def _claude(settings: LLMSettings, *, allow_free_tier: bool = False) -> LLMProvider:
    from .claude import ClaudeProvider
    return ClaudeProvider(settings)


def _gemini(settings: LLMSettings, *, allow_free_tier: bool = False) -> LLMProvider:
    from .gemini import GeminiProvider
    return GeminiProvider(settings, allow_free_tier=allow_free_tier)


PROVIDERS: dict[str, Callable[..., LLMProvider]] = {"claude": _claude, "gemini": _gemini}


def create_provider(settings: LLMSettings | None = None, *, allow_free_tier: bool = False) -> LLMProvider:
    """allow_free_tier: a provider tier whose terms let the vendor use prompts (Gemini's free tier) is refused unless the caller
    passes True, whatever the environment says. Only two callers do: the synthetic evaluation, and the review job handler after
    jobs.free_tier_refusal found the repository opted in (REVIEW_FREE_TIER_REPOS) and public, confirmed with GitHub."""
    settings = settings or LLMSettings.from_env()
    factory = PROVIDERS.get(settings.provider)
    if factory is None:
        raise ConfigurationError(f"Unknown LLM_PROVIDER '{settings.provider}'. Known: {', '.join(sorted(PROVIDERS))}.")
    return factory(settings, allow_free_tier=allow_free_tier)
