"""
Coverage of a review (docs/30 §L3), computed mechanically, never taken from the model: which changed symbols had their source in
front of the model, so "no findings" can be told apart from "not looked at".

A changed symbol counts as reviewed when its source (base source for a REMOVED symbol) was shown to the model, either in the
initial context or by a tool call whose lines overlap the symbol's lines (`seen`, the agent's record of every source block it
was shown). Having been shown the code does not mean it was understood; it is the strongest claim that can be checked.
"""
from __future__ import annotations

from typing import Optional

MAX_LISTED = 200


def _overlaps(spans: list, start: Optional[int], end: Optional[int]) -> bool:
    if start is None:
        return False
    end = end if end is not None else start
    return any(a <= end and start <= b for a, b in spans)


def compute_coverage(context, seen: Optional[dict]) -> dict:
    """context: the review's InitialContext (or None); seen: {version: {path: [[a, b], ...]}} from the agent's result."""
    if context is None:
        return {"available": False}
    b = context.bundle
    seen = seen or {}
    shown = set(context.source_shown) if context.source_shown is not None else set(range(len(b.symbols)))
    reviewed, not_reviewed = [], []
    for i, s in enumerate(b.symbols):
        version = "base" if s.change == "REMOVED" else "pr"
        start, end = ((s.base_source_start_line, s.base_source_end_line) if version == "base"
                      else (s.source_start_line, s.source_end_line))
        err = s.base_source_error if version == "base" else s.source_error
        source = s.base_source if version == "base" else s.source
        entry = {"symbol_id": s.symbol_id if version == "pr" else (s.base_symbol_id or s.symbol_id),
                 "qualified_name": s.qualified_name, "path": s.path, "change": s.change, "version": version}
        if i in shown and source is not None:
            reviewed.append({**entry, "how": "initial_context"})
        elif _overlaps(seen.get(version, {}).get(s.path, []), start, end):
            reviewed.append({**entry, "how": "fetched_with_tools"})
        elif err:
            not_reviewed.append({**entry, "reason": f"source unavailable ({err})"})
        elif start is None:
            not_reviewed.append({**entry, "reason": "no line range recorded"})
        else:
            not_reviewed.append({**entry, "reason": "left out of the initial context by the token budget and not fetched"})
    not_looked_up = max(0, b.symbols_total - len(b.symbols))
    return {
        "available": True,
        "symbols_total": b.symbols_total,
        "reviewed": len(reviewed),
        "not_reviewed": len(not_reviewed) + not_looked_up,
        "symbols_reviewed": reviewed[:MAX_LISTED],
        "symbols_not_reviewed": not_reviewed[:MAX_LISTED],
        "not_looked_up": not_looked_up,
        "not_looked_up_reason": ("not looked up when the context was built"
                                 + (f" ({b.omitted_for_time} because the time budget ran out)" if b.omitted_for_time else "")
                                 ) if not_looked_up else None,
        "listed_truncated": len(reviewed) > MAX_LISTED or len(not_reviewed) > MAX_LISTED,
    }
