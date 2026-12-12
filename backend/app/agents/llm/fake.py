"""
ScriptedProvider: a provider that replays prepared turns. Used by every test that exercises an agent loop, so loops, budgets
and failure handling are tested deterministically and without API calls.

    provider = ScriptedProvider([
        scripted_turn(tool_calls=[("get_symbol", {"symbol_id": "s1"})], input_tokens=1200, output_tokens=80),
        scripted_turn(text="done", input_tokens=1500, output_tokens=40),
    ])

An item may also be an exception instance (raised by that send) or a callable(request) -> LLMTurn.
`provider.requests` records what each send was asked.
"""
from __future__ import annotations

import itertools
from typing import Callable, Optional, Sequence, Union

from .base import (LLMProvider, LLMSession, LLMTurn, Message, ScriptedRequest, StopReason, ToolCall, ToolSpec, Usage,
                   message_chars, static_prefix_tokens)

ScriptItem = Union[LLMTurn, Exception, Callable[[ScriptedRequest], LLMTurn]]
_ids = itertools.count(1)


def scripted_turn(text: str = "", *, tool_calls: Sequence[tuple[str, dict]] = (), stop: Optional[StopReason] = None,
                  input_tokens: int = 100, output_tokens: int = 20, cache_read_tokens: int = 0, cache_write_tokens: int = 0,
                  model: str = "scripted-model", latency_ms: int = 5, refusal_category: Optional[str] = None) -> LLMTurn:
    calls = [ToolCall(id=f"call_{next(_ids)}", name=n, arguments=dict(a)) for n, a in tool_calls]
    return LLMTurn(text=text, tool_calls=calls, stop=stop or (StopReason.TOOL_USE if calls else StopReason.END),
                   usage=Usage(input_tokens, output_tokens, cache_read_tokens, cache_write_tokens), model=model,
                   latency_ms=latency_ms, request_id=f"req_scripted_{next(_ids)}", refusal_category=refusal_category)


class ScriptExhausted(AssertionError):
    pass


class ScriptedSession(LLMSession):
    def __init__(self, provider: "ScriptedProvider", system: str, tools: Sequence[ToolSpec]):
        self._p, self._system, self._tools = provider, system, list(tools)
        self._history = 0

    def estimate_next_input_tokens(self, message: Message) -> int:
        return static_prefix_tokens(self._system, self._tools) + int(message_chars(message) / 3.5) + self._p.history_tokens_per_turn * self._history

    def send(self, message: Message, *, max_tokens: Optional[int] = None, note: Optional[str] = None) -> LLMTurn:
        req = ScriptedRequest(system=self._system, tools=self._tools, message=message, max_tokens=max_tokens or self._p.max_tokens,
                              history_len=self._history, note=note)
        self._p.requests.append(req)
        if not self._p.script:
            raise ScriptExhausted("the scripted provider has no more turns")
        item = self._p.script.pop(0)
        if isinstance(item, Exception):
            raise item
        turn = item(req) if callable(item) else item
        self._history += 1
        return turn


class ScriptedProvider(LLMProvider):
    name = "scripted"

    def __init__(self, script: Sequence[ScriptItem], *, model: str = "scripted-model", max_tokens: int = 4000,
                 history_tokens_per_turn: int = 0, fallback_models: Optional[tuple] = None):
        self.fallback_models = fallback_models
        self.script = list(script)
        self.model = model
        self.max_tokens = max_tokens
        self.history_tokens_per_turn = history_tokens_per_turn
        self.requests: list[ScriptedRequest] = []

    def start_session(self, *, system: str, tools: Sequence[ToolSpec] = ()) -> ScriptedSession:
        return ScriptedSession(self, system, tools)
