"""
Provider-independent LLM interface.

It is SESSION-based on purpose: `session = provider.start_session(system, tools)`, then `turn = session.send(...)` once per
step of the loop. The session keeps the transcript in the provider's own wire format. Claude, for one, requires the
assistant content of every turn (including reasoning blocks) to be sent back unchanged and the history to only grow; a
neutral "list of messages" type would lose exactly that. An agent sees only the neutral types below.
"""
from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional, Sequence, Union

CHARS_PER_TOKEN = 3.5                               # conservative estimate for code-heavy text (used for budget checks only)


def estimate_tokens(text: str) -> int:
    return int(len(text) / CHARS_PER_TOKEN) + 1


class StopReason(str, Enum):
    TOOL_USE = "tool_use"                           # the model asked for tool calls: run them and send the results
    END = "end"                                     # the model finished its turn
    MAX_TOKENS = "max_tokens"                       # the response was cut by max_tokens
    REFUSAL = "refusal"                             # the provider declined (category in LLMTurn.refusal_category)
    PAUSE = "pause"                                 # the provider paused a long turn; send again to continue
    OTHER = "other"


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass(frozen=True)
class ToolResult:
    call_id: str
    content: str
    is_error: bool = False


@dataclass
class Usage:
    input_tokens: int = 0                           # uncached input
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    @property
    def total_input_tokens(self) -> int:
        return self.input_tokens + self.cache_read_tokens + self.cache_write_tokens

    @property
    def total_tokens(self) -> int:
        return self.total_input_tokens + self.output_tokens


@dataclass
class LLMTurn:
    text: str
    tool_calls: list[ToolCall]
    stop: StopReason
    usage: Usage
    model: str                                      # the model that actually answered (may differ after a fallback)
    latency_ms: int = 0
    request_id: Optional[str] = None
    retry_wait_ms: int = 0                          # part of latency_ms spent waiting before retries (rate limits, 5xx)
    raw_stop_reason: Optional[str] = None
    refusal_category: Optional[str] = None


class LLMError(Exception):
    """A call that produced no turn. `retryable` says whether a later attempt may succeed (the SDK already retried)."""
    code = "LLM_ERROR"
    retryable = False

    def __init__(self, message: str, *, status: Optional[int] = None, request_id: Optional[str] = None):
        super().__init__(message)
        self.message, self.status, self.request_id = message, status, request_id


class LLMAuthError(LLMError):
    code = "LLM_AUTH"


class LLMBadRequest(LLMError):
    code = "LLM_BAD_REQUEST"


class LLMRateLimited(LLMError):
    code = "LLM_RATE_LIMITED"
    retryable = True


class LLMUnavailable(LLMError):
    code = "LLM_UNAVAILABLE"
    retryable = True


class LLMTimeout(LLMError):
    code = "LLM_TIMEOUT"
    retryable = True


Message = Union[str, Sequence[ToolResult]]


def message_chars(message: Message) -> int:
    if isinstance(message, str):
        return len(message)
    return sum(len(r.content) + 64 for r in message)


class LLMSession(ABC):
    @abstractmethod
    def send(self, message: Message, *, max_tokens: Optional[int] = None, note: Optional[str] = None) -> LLMTurn:
        """Append `message` (user text or the results of the previous turn's tool calls) and return the next turn.
        `note` is an instruction from PatchProof itself sent after tool results as plain text (never inside a result, which
        the model treats as untrusted data). On LLMError the transcript is unchanged, so the same message can be sent again."""

    @abstractmethod
    def estimate_next_input_tokens(self, message: Message) -> int:
        """Upper-leaning estimate of the input tokens the next `send(message)` will bill (for budget checks)."""


class LLMProvider(ABC):
    name: str
    model: str
    max_tokens: int
    fallback_models: Optional[tuple] = None         # where the provider may route a call: None none, () its choice, (m,) named

    @abstractmethod
    def start_session(self, *, system: str, tools: Sequence[ToolSpec] = ()) -> LLMSession: ...


def static_prefix_tokens(system: str, tools: Sequence[ToolSpec]) -> int:
    tool_text = json.dumps([{"name": t.name, "description": t.description, "input_schema": t.input_schema} for t in tools])
    return estimate_tokens(system) + estimate_tokens(tool_text)


@dataclass
class ScriptedRequest:
    """What a scripted session was asked (tests assert on it)."""
    system: str
    tools: list[ToolSpec]
    message: Message
    max_tokens: int
    history_len: int = 0
    note: Optional[str] = None
    extra: dict = field(default_factory=dict)
