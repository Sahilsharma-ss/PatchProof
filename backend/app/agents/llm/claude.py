"""
Claude provider on the official Anthropic SDK (Messages API; this code runs the tool loop itself, it does not use
Managed Agents, so the tools stay inside the backend next to the database).

Request shape, per turn:
  * adaptive thinking (Claude Opus 5.5 cannot disable it) with an explicit `effort`;
  * tools with `strict: true`; tool_choice left at `auto` (Opus 5.5 rejects forced tool choice);
  * prompt caching: top-level `cache_control` caches the growing prefix, so every turn after the first re-reads the
    history at the cache-read price;
  * server-side refusal fallback (`fallbacks: "default"` or a named model, beta header) unless LLM_FALLBACK=off; the model that answered is
    `LLMTurn.model`.
The assistant content of each response is appended to the transcript unchanged (required for reasoning blocks); the history
only grows. A failed request leaves the transcript as it was.
"""
from __future__ import annotations

import json
import time
from typing import Any, Optional, Sequence

from .base import (LLMAuthError, LLMBadRequest, LLMError, LLMProvider, LLMRateLimited, LLMSession, LLMTimeout, LLMTurn,
                   LLMUnavailable, Message, StopReason, ToolCall, ToolResult, ToolSpec, Usage, estimate_tokens, message_chars,
                   static_prefix_tokens)
from .config import LLMSettings

FALLBACK_BETA = "server-side-fallback-2026-07-01"

_STOPS = {
    "tool_use": StopReason.TOOL_USE, "end_turn": StopReason.END, "stop_sequence": StopReason.END,
    "max_tokens": StopReason.MAX_TOKENS, "refusal": StopReason.REFUSAL, "pause_turn": StopReason.PAUSE,
}


def _map_error(exc: Exception) -> LLMError:
    import anthropic

    rid = getattr(exc, "request_id", None)
    status = getattr(exc, "status_code", None)
    msg = getattr(exc, "message", None) or str(exc) or exc.__class__.__name__
    if isinstance(exc, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
        return LLMAuthError(msg, status=status, request_id=rid)
    if isinstance(exc, anthropic.RateLimitError):
        return LLMRateLimited(msg, status=status, request_id=rid)
    if isinstance(exc, anthropic.APITimeoutError):                 # a subclass of APIConnectionError: check it first
        return LLMTimeout(msg, request_id=rid)
    if isinstance(exc, anthropic.APIConnectionError):
        return LLMUnavailable(msg, request_id=rid)
    if isinstance(exc, anthropic.APIStatusError):
        if status is not None and status >= 500:
            return LLMUnavailable(msg, status=status, request_id=rid)
        return LLMBadRequest(msg, status=status, request_id=rid)
    return LLMError(msg)


def _tool_param(t: ToolSpec) -> dict:
    return {"name": t.name, "description": t.description, "input_schema": t.input_schema, "strict": True}


def _user_content(message: Message, note: Optional[str] = None) -> Any:
    if isinstance(message, str):
        return message if not note else [{"type": "text", "text": message}, {"type": "text", "text": note}]
    blocks = [{"type": "tool_result", "tool_use_id": r.call_id, "content": r.content, "is_error": bool(r.is_error)} for r in message]
    return blocks + ([{"type": "text", "text": note}] if note else [])


class ClaudeSession(LLMSession):
    def __init__(self, provider: "ClaudeProvider", system: str, tools: Sequence[ToolSpec]):
        self._p = provider
        self._system = system
        self._tools = list(tools)
        self._messages: list[dict] = []
        self._last_context_tokens: Optional[int] = None       # input + output of the previous turn, as billed

    def estimate_next_input_tokens(self, message: Message) -> int:
        base = self._last_context_tokens if self._last_context_tokens is not None else static_prefix_tokens(self._system, self._tools)
        return base + int(message_chars(message) / 3.5) + 64

    def _request(self, messages: list[dict], max_tokens: int) -> dict:
        s = self._p.settings
        req = {
            "model": s.model,
            "max_tokens": max_tokens,
            "system": [{"type": "text", "text": self._system}],
            "messages": messages,
            "thinking": {"type": "adaptive"},
            "output_config": {"effort": s.effort},
            "cache_control": {"type": "ephemeral"},
        }
        if self._tools:
            req["tools"] = [_tool_param(t) for t in self._tools]
        if s.fallback != "off":
            req["betas"] = [FALLBACK_BETA]
            req["fallbacks"] = "default" if s.fallback == "default" else [{"model": s.fallback}]
        return req

    def send(self, message: Message, *, max_tokens: Optional[int] = None, note: Optional[str] = None) -> LLMTurn:
        if not isinstance(message, str) and not message:
            raise ValueError("send() needs text or at least one tool result.")
        mt = max_tokens or self._p.settings.max_tokens
        messages = self._messages + [{"role": "user", "content": _user_content(message, note)}]
        req = self._request(messages, mt)
        started = time.monotonic()
        try:
            if "fallbacks" in req:
                resp = self._p.client.beta.messages.create(**req)
            else:
                resp = self._p.client.messages.create(**req)
        except Exception as exc:                                    # noqa: BLE001 - every SDK error becomes an LLMError
            import anthropic
            if isinstance(exc, anthropic.AnthropicError):
                raise _map_error(exc) from exc
            raise
        latency = int((time.monotonic() - started) * 1000)

        self._messages = messages + [{"role": "assistant", "content": resp.content}]   # unchanged, append-only
        u = resp.usage
        usage = Usage(input_tokens=int(getattr(u, "input_tokens", 0) or 0), output_tokens=int(getattr(u, "output_tokens", 0) or 0),
                      cache_read_tokens=int(getattr(u, "cache_read_input_tokens", 0) or 0),
                      cache_write_tokens=int(getattr(u, "cache_creation_input_tokens", 0) or 0))
        self._last_context_tokens = usage.total_tokens
        text, calls = [], []
        for block in resp.content:
            btype = getattr(block, "type", None)
            if btype == "text":
                text.append(block.text)
            elif btype == "tool_use":
                args = block.input if isinstance(block.input, dict) else json.loads(block.input or "{}")
                calls.append(ToolCall(id=block.id, name=block.name, arguments=args))
        raw_stop = getattr(resp, "stop_reason", None)
        details = getattr(resp, "stop_details", None)
        return LLMTurn(text="".join(text), tool_calls=calls, stop=_STOPS.get(raw_stop, StopReason.OTHER), usage=usage,
                       model=getattr(resp, "model", None) or self._p.settings.model, latency_ms=latency,
                       request_id=getattr(resp, "_request_id", None), raw_stop_reason=raw_stop,
                       refusal_category=getattr(details, "category", None) if raw_stop == "refusal" and details else None)


class ClaudeProvider(LLMProvider):
    name = "claude"

    def __init__(self, settings: LLMSettings, client: Any = None):
        self.settings = settings
        self.model = settings.model
        self.max_tokens = settings.max_tokens
        self.fallback_models = settings.fallback_models
        if client is None:
            import anthropic
            client = anthropic.Anthropic(timeout=settings.timeout_s, max_retries=settings.max_retries)
        self.client = client

    def start_session(self, *, system: str, tools: Sequence[ToolSpec] = ()) -> ClaudeSession:
        return ClaudeSession(self, system, tools)


__all__ = ["ClaudeProvider", "ClaudeSession", "FALLBACK_BETA", "estimate_tokens", "ToolResult"]
