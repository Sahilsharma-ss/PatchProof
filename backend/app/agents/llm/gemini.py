"""
Gemini provider on the Gemini API's REST `generateContent` method, called with httpx (already a backend dependency; no SDK).

Request shape, per turn (POST {base}/models/{model}:generateContent, key in the `x-goog-api-key` header, never in the URL):
  * systemInstruction, the growing `contents` transcript (roles "user" / "model");
  * tools as functionDeclarations with `parametersJsonSchema` (the tools' JSON Schema as written; the OpenAPI-subset
    `parameters` field would need a lossy conversion);
  * generationConfig: maxOutputTokens and thinkingConfig.thinkingLevel from LLM_EFFORT.
The model's content of every turn is appended to the transcript UNCHANGED: Gemini attaches `thoughtSignature`s to parts
(function-call parts included) that must be sent back as they came. Function results go back as `functionResponse` parts in a
"user" content, with the call's `id` when the model gave one. A failed request leaves the transcript as it was.

Usage: `promptTokenCount` already includes `cachedContentTokenCount` (implicit caching), so uncached input = prompt - cached
(+ toolUsePromptTokenCount); thinking tokens (`thoughtsTokenCount`) are billed as output. There is no server-side fallback.

Settings (environment; the key is never logged, stored or put in a URL):
    GEMINI_API_KEY                      required
    GEMINI_BILLING             paid     paid | free. free prices every Gemini call at $0 (llm/pricing.py); token and call limits
                                        still apply, cost limits then do not constrain anything
    GEMINI_FREE_TIER_DATA_USE_OK        must be "yes" when GEMINI_BILLING=free: on the free tier Google may use prompts and
                                        responses to improve its products and human reviewers may read them, so free-tier
                                        use must be a deliberate choice (synthetic evaluation cases: fine; private code: not)
    GEMINI_MAX_RETRY_WAIT_S    60       longest wait honoured for one retry (free-tier 429s carry long waits once a daily
                                        quota is spent; those fail fast instead of stalling the run)
LLM_MAX_RETRIES / LLM_TIMEOUT_S / LLM_MAX_TOKENS / LLM_EFFORT / LLM_MODEL are shared with Claude (config.py).
"""
from __future__ import annotations

import os
import random
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional, Sequence

import httpx

from app.agents.core.errors import ConfigurationError

from .base import (LLMAuthError, LLMBadRequest, LLMError, LLMProvider, LLMRateLimited, LLMSession, LLMTimeout, LLMTurn,
                   LLMUnavailable, Message, StopReason, ToolCall, ToolSpec, Usage, message_chars, static_prefix_tokens)
from .config import LLMSettings

BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
THINKING_LEVELS = {"low": "LOW", "medium": "MEDIUM", "high": "HIGH", "xhigh": "XHIGH"}
REFUSALS = {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "LANGUAGE", "IMAGE_SAFETY",
            "IMAGE_PROHIBITED_CONTENT"}
RETRY_STATUSES = {408, 429, 500, 502, 503, 504}
_DURATION = re.compile(r"^\s*(\d+(?:\.\d+)?)s\s*$")


@dataclass(frozen=True)
class GeminiSettings:
    api_key: str = field(repr=False)
    billing: str = "paid"
    max_retry_wait_s: float = 60.0

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "GeminiSettings":
        env = os.environ if env is None else env
        key = (env.get("GEMINI_API_KEY") or "").strip()
        if not key:
            raise ConfigurationError("LLM_PROVIDER=gemini needs GEMINI_API_KEY in the environment.")
        billing = (env.get("GEMINI_BILLING") or "paid").strip().lower()
        if billing not in ("paid", "free"):
            raise ConfigurationError("GEMINI_BILLING must be 'paid' or 'free'.")
        if billing == "free" and (env.get("GEMINI_FREE_TIER_DATA_USE_OK") or "").strip().lower() != "yes":
            raise ConfigurationError(
                "GEMINI_BILLING=free: on the Gemini API free tier Google may use prompts and responses to improve its products "
                "and human reviewers may read them. Set GEMINI_FREE_TIER_DATA_USE_OK=yes only for code that may be shared "
                "that way (e.g. the synthetic evaluation cases), never for private repositories.")
        raw = (env.get("GEMINI_MAX_RETRY_WAIT_S") or "").strip()
        try:
            wait = float(raw) if raw else cls.max_retry_wait_s
        except ValueError:
            raise ConfigurationError("GEMINI_MAX_RETRY_WAIT_S must be a number.")
        if not 0 <= wait <= 600:
            raise ConfigurationError("GEMINI_MAX_RETRY_WAIT_S must be between 0 and 600.")
        return cls(api_key=key, billing=billing, max_retry_wait_s=wait)


def _error_message(resp: httpx.Response) -> tuple[str, dict]:
    try:
        err = resp.json().get("error") or {}
    except ValueError:
        err = {}
    msg = str(err.get("message") or resp.reason_phrase or f"HTTP {resp.status_code}")[:500]
    status = err.get("status")
    return (f"{status}: {msg}" if status else msg), err


def _retry_delay(err: dict) -> Optional[float]:
    """google.rpc.RetryInfo.retryDelay ("12s"/"1.5s"), when the error carries one."""
    for d in err.get("details") or []:
        if isinstance(d, dict) and str(d.get("@type", "")).endswith("RetryInfo"):
            m = _DURATION.match(str(d.get("retryDelay", "")))
            if m:
                return float(m.group(1))
    return None


def _map_status(status: int, msg: str) -> LLMError:
    if status in (401, 403):
        return LLMAuthError(msg, status=status)
    if status == 429:
        return LLMRateLimited(msg, status=status)
    if status in (408, 504):
        return LLMTimeout(msg, status=status)
    if status >= 500:
        return LLMUnavailable(msg, status=status)
    return LLMBadRequest(msg, status=status)              # 400, 402, 404 (unknown model), ...


def _declaration(t: ToolSpec) -> dict:
    return {"name": t.name, "description": t.description, "parametersJsonSchema": t.input_schema}


class GeminiSession(LLMSession):
    def __init__(self, provider: "GeminiProvider", system: str, tools: Sequence[ToolSpec]):
        self._p = provider
        self._system = system
        self._tools = list(tools)
        self._contents: list[dict] = []
        self._calls: dict[str, tuple[str, Optional[str]]] = {}   # our call id -> (function name, Gemini's id or None)
        self._seq = 0
        self._last_context_tokens: Optional[int] = None

    def estimate_next_input_tokens(self, message: Message) -> int:
        base = self._last_context_tokens if self._last_context_tokens is not None else static_prefix_tokens(self._system, self._tools)
        return base + int(message_chars(message) / 3.5) + 64

    def _user_parts(self, message: Message, note: Optional[str]) -> list[dict]:
        if isinstance(message, str):
            parts = [{"text": message}]
        else:
            parts = []
            for r in message:
                if r.call_id not in self._calls:
                    raise ValueError(f"tool result for unknown call id {r.call_id!r}")
                name, gid = self._calls[r.call_id]
                fr: dict[str, Any] = {"name": name, "response": {"error" if r.is_error else "output": r.content}}
                if gid:
                    fr["id"] = gid
                parts.append({"functionResponse": fr})
        return parts + ([{"text": note}] if note else [])

    def _with_user(self, parts: list[dict]) -> list[dict]:
        # Keep strict user/model alternation: after a turn that produced no model content, the next user parts are merged
        # into the previous user content instead of starting a second consecutive one.
        if self._contents and self._contents[-1].get("role") == "user":
            last = self._contents[-1]
            return self._contents[:-1] + [{"role": "user", "parts": list(last["parts"]) + parts}]
        return self._contents + [{"role": "user", "parts": parts}]

    def _body(self, contents: list[dict], max_tokens: int) -> dict:
        s = self._p.settings
        body: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {"maxOutputTokens": max_tokens, "thinkingConfig": {"thinkingLevel": THINKING_LEVELS[s.effort]}},
        }
        if self._system:
            body["systemInstruction"] = {"parts": [{"text": self._system}]}
        if self._tools:
            body["tools"] = [{"functionDeclarations": [_declaration(t) for t in self._tools]}]
            body["toolConfig"] = {"functionCallingConfig": {"mode": "AUTO"}}
        return body

    def send(self, message: Message, *, max_tokens: Optional[int] = None, note: Optional[str] = None) -> LLMTurn:
        if not isinstance(message, str) and not message:
            raise ValueError("send() needs text or at least one tool result.")
        mt = max_tokens or self._p.settings.max_tokens
        contents = self._with_user(self._user_parts(message, note))
        started, waits = time.monotonic(), []
        data = self._p.post(self._body(contents, mt), waits=waits)    # raises LLMError; transcript untouched
        latency = int((time.monotonic() - started) * 1000)
        return self._turn(contents, data, latency, retry_wait_ms=int(sum(waits) * 1000))

    def _turn(self, contents: list[dict], data: dict, latency: int, retry_wait_ms: int = 0) -> LLMTurn:
        um = data.get("usageMetadata") or {}
        prompt, cached = int(um.get("promptTokenCount") or 0), int(um.get("cachedContentTokenCount") or 0)
        out = int(um.get("candidatesTokenCount") or 0) + int(um.get("thoughtsTokenCount") or 0)
        usage = Usage(input_tokens=max(prompt - cached, 0) + int(um.get("toolUsePromptTokenCount") or 0), output_tokens=out,
                      cache_read_tokens=cached, cache_write_tokens=0)
        self._last_context_tokens = int(um.get("totalTokenCount") or 0) or usage.total_tokens
        common = dict(usage=usage, model=self._p.model, latency_ms=latency, request_id=data.get("responseId"),
                      retry_wait_ms=retry_wait_ms)

        candidates = data.get("candidates") or []
        if not candidates:                                           # the prompt itself was blocked
            block = (data.get("promptFeedback") or {}).get("blockReason") or "NO_CANDIDATE"
            self._contents = contents
            return LLMTurn(text="", tool_calls=[], stop=StopReason.REFUSAL, raw_stop_reason=block,
                           refusal_category=block.lower(), **common)

        cand = candidates[0]
        content = cand.get("content") or {}
        parts = content.get("parts") or []
        self._contents = contents + ([{**content, "role": "model"}] if parts else [])   # verbatim: thought signatures kept
        text, calls = [], []
        for part in parts:
            if "text" in part and not part.get("thought"):
                text.append(part["text"])
            fc = part.get("functionCall")
            if fc:
                self._seq += 1
                cid = f"gemini_call_{self._seq}"
                self._calls[cid] = (fc.get("name", ""), fc.get("id"))
                args = fc.get("args") if isinstance(fc.get("args"), dict) else {}
                calls.append(ToolCall(id=cid, name=fc.get("name", ""), arguments=args))
        finish = cand.get("finishReason") or "FINISH_REASON_UNSPECIFIED"
        if finish == "MAX_TOKENS":
            stop = StopReason.MAX_TOKENS
        elif finish in REFUSALS:
            stop = StopReason.REFUSAL
        elif calls:
            stop = StopReason.TOOL_USE
        elif finish == "STOP":
            stop = StopReason.END
        else:                                                        # MALFORMED_FUNCTION_CALL, TOO_MANY_TOOL_CALLS, ...
            stop = StopReason.OTHER
        return LLMTurn(text="".join(text), tool_calls=calls if stop != StopReason.REFUSAL else [], stop=stop,
                       raw_stop_reason=finish, refusal_category=finish.lower() if stop == StopReason.REFUSAL else None,
                       **common)


class GeminiProvider(LLMProvider):
    name = "gemini"
    fallback_models = None                              # no server-side fallback: always the requested model's price

    def __init__(self, settings: LLMSettings, gemini: GeminiSettings | None = None, *, client: httpx.Client | None = None,
                 sleep: Callable[[float], None] = time.sleep, allow_free_tier: bool = False):
        if settings.effort not in THINKING_LEVELS:
            raise ConfigurationError(f"LLM_EFFORT={settings.effort} has no Gemini thinking level.")
        self.settings = settings
        self.gemini = gemini or GeminiSettings.from_env()
        if self.gemini.billing == "free" and not allow_free_tier:
            raise ConfigurationError(
                "GEMINI_BILLING=free is refused here: on the free tier Google may use prompts (repository source) to improve "
                "its products. Only the synthetic evaluation (scripts/eval_logic_agent.py) and review jobs of opted-in public "
                "repositories (REVIEW_FREE_TIER_REPOS) may use it; anything else needs GEMINI_BILLING=paid or another provider.")
        self.model = settings.model
        self.max_tokens = settings.max_tokens
        self.client = client or httpx.Client(timeout=settings.timeout_s)
        self._sleep = sleep

    def start_session(self, *, system: str, tools: Sequence[ToolSpec] = ()) -> GeminiSession:
        return GeminiSession(self, system, tools)

    def post(self, body: dict, *, waits: Optional[list] = None) -> dict:
        """One generateContent call with bounded retries (LLM_MAX_RETRIES) on 408/429/5xx and transport errors, honouring the
        server's RetryInfo delay up to GEMINI_MAX_RETRY_WAIT_S; a longer requested wait fails fast as LLMRateLimited.
        waits: seconds slept before each retry are appended (so latency can be split into model time and waiting)."""
        waits = waits if waits is not None else []
        url = f"{BASE_URL}/models/{self.model}:generateContent"
        headers = {"x-goog-api-key": self.gemini.api_key, "Content-Type": "application/json"}
        attempts = self.settings.max_retries + 1
        for attempt in range(attempts):
            last = attempt == attempts - 1
            try:
                resp = self.client.post(url, json=body, headers=headers)
            except httpx.TimeoutException as exc:
                if last:
                    raise LLMTimeout(f"Gemini request timed out after {self.settings.timeout_s}s") from exc
                waits.append(self._backoff(attempt, None))
                self._sleep(waits[-1])
                continue
            except httpx.TransportError as exc:
                if last:
                    raise LLMUnavailable(f"Gemini connection failed: {exc.__class__.__name__}") from exc
                waits.append(self._backoff(attempt, None))
                self._sleep(waits[-1])
                continue
            if resp.status_code == 200:
                try:
                    return resp.json()
                except ValueError as exc:
                    raise LLMUnavailable("Gemini returned a response that is not JSON", status=200) from exc
            msg, err = _error_message(resp)
            if resp.status_code not in RETRY_STATUSES or last:
                raise _map_status(resp.status_code, msg)
            delay = self._backoff(attempt, _retry_delay(err))
            if delay > self.gemini.max_retry_wait_s:
                raise _map_status(resp.status_code, f"{msg} (retry requested in {delay:.0f}s, more than "
                                                    f"GEMINI_MAX_RETRY_WAIT_S={self.gemini.max_retry_wait_s:.0f})")
            waits.append(delay)
            self._sleep(delay)
        raise AssertionError("unreachable")

    @staticmethod
    def _backoff(attempt: int, server_delay: Optional[float]) -> float:
        if server_delay is not None:
            return server_delay
        return min(2 ** attempt, 30) + random.uniform(0, 0.5)


__all__ = ["GeminiProvider", "GeminiSession", "GeminiSettings", "BASE_URL", "THINKING_LEVELS"]
