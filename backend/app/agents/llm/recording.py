"""
A provider wrapper that keeps the full transcript of every session in memory, for the CLI's `--trace-file` (docs/30 §L3).

Transcripts contain repository source code, so they are never stored in the database or logged; the CLI writes them only to a
local file the operator names, outside the git work tree, with owner-only permissions. Wrapping changes nothing about the calls:
the inner provider's sessions receive exactly the same arguments, and errors propagate unchanged (they are recorded too).
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict
from pathlib import Path
from typing import Optional, Sequence

from .base import LLMError, LLMProvider, LLMSession, LLMTurn, Message, ToolSpec


def _message(message: Message):
    if isinstance(message, str):
        return {"text": message}
    return {"tool_results": [{"call_id": r.call_id, "is_error": r.is_error, "content": r.content} for r in message]}


class RecordingSession(LLMSession):
    def __init__(self, inner: LLMSession, log: list):
        self._inner, self._log = inner, log

    def estimate_next_input_tokens(self, message: Message) -> int:
        return self._inner.estimate_next_input_tokens(message)

    def send(self, message: Message, *, max_tokens: Optional[int] = None, note: Optional[str] = None) -> LLMTurn:
        entry = {"request": {**_message(message), "note": note, "max_tokens": max_tokens}}
        self._log.append(entry)
        try:
            turn = self._inner.send(message, max_tokens=max_tokens, note=note)
        except LLMError as e:
            entry["error"] = {"code": e.code, "status": e.status}
            raise
        entry["response"] = {"text": turn.text, "tool_calls": [asdict(c) for c in turn.tool_calls], "stop": turn.stop.value,
                             "model": turn.model, "usage": asdict(turn.usage), "latency_ms": turn.latency_ms,
                             "retry_wait_ms": turn.retry_wait_ms,
                             "request_id": turn.request_id, "refusal_category": turn.refusal_category}
        return turn


class RecordingProvider(LLMProvider):
    def __init__(self, inner: LLMProvider):
        self.inner = inner
        self.name, self.model, self.max_tokens = inner.name, inner.model, inner.max_tokens
        self.fallback_models = inner.fallback_models
        self.sessions: list[dict] = []

    def start_session(self, *, system: str, tools: Sequence[ToolSpec] = ()) -> LLMSession:
        log: list = []
        self.sessions.append({"system": system, "tools": [t.name for t in tools], "turns": log})
        return RecordingSession(self.inner.start_session(system=system, tools=tools), log)

    def __getattr__(self, name):                       # e.g. ScriptedProvider.requests for the CLI's --trace output
        return getattr(self.inner, name)

    def to_json(self) -> dict:
        return {"provider": self.name, "model": self.model, "sessions": self.sessions}


def refuse_inside(path: Path, roots: Sequence[Path]) -> Optional[str]:
    """A reason to refuse writing a transcript at `path` (inside a git work tree), or None."""
    p = path.expanduser().resolve()
    for root in roots:
        r = root.resolve()
        if p == r or r in p.parents:
            return f"{p} is inside the git work tree {r}; transcripts contain source code and must be written elsewhere"
    for parent in [p.parent, *p.parent.parents]:
        if (parent / ".git").exists():
            return f"{p} is inside the git work tree {parent}; transcripts contain source code and must be written elsewhere"
    return None


def write_transcript(path: Path, data: dict) -> Path:
    """Write owner-only (0600); refuses to replace an existing file."""
    p = path.expanduser().resolve()
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=1, default=str)
    return p
