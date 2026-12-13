"""
Coverage of a review (docs/30 §L3), computed mechanically, never taken from the model: which changed symbols had their source in
front of the model, so "no findings" can be told apart from "not looked at".

A changed symbol counts as reviewed when its source (base source for a REMOVED symbol) was shown to the model, either in the
initial context or by a tool call whose lines overlap the symbol's lines (`seen`, the agent's record of every source block it
was shown). Having been shown the code does not mean it was understood; it is the strongest claim that can be checked.

A file-level entry (FILE_ADDED, FILE_DELETED, ...: the file as a whole, with no symbol and no line range of its own) counts as
reviewed when every line of the file was shown (its line count from the changed-file list; base for FILE_DELETED). Before
docs/34 such an entry always fell through to "no line range recorded", so a new file read in full still showed as not looked
at. When the line count is unknown the old reason is kept; when the file was only partly shown, the lines not shown are named.
"""
from __future__ import annotations

from typing import Optional

MAX_LISTED = 200


def _overlaps(spans: list, start: Optional[int], end: Optional[int]) -> bool:
    if start is None:
        return False
    end = end if end is not None else start
    return any(a <= end and start <= b for a, b in spans)


def _missing(spans: list, total: int) -> list[tuple[int, int]]:
    out, n = [], 1
    for a, b in sorted(spans):
        if a > n:
            out.append((n, min(a - 1, total)))
        n = max(n, b + 1)
        if n > total:
            break
    if n <= total:
        out.append((n, total))
    return [(a, b) for a, b in out if a <= b]


def _file_level(s, seen: dict, line_counts: dict) -> tuple[Optional[str], Optional[str]]:
    """(how, None) when the whole file was shown, (None, reason) otherwise; (None, None) when it cannot be judged."""
    version = "base" if s.change == "FILE_DELETED" else "pr"
    total = line_counts.get(s.path) if version == "pr" else None
    if not total:
        return None, None
    gaps = _missing(seen.get(version, {}).get(s.path, []), total)
    if not gaps:
        return "whole_file_shown", None
    shown = ", ".join(f"{a}-{b}" if a != b else str(a) for a, b in gaps[:5]) + (" ..." if len(gaps) > 5 else "")
    return None, f"file-level change; lines {shown} of {total} were not shown"


def compute_coverage(context, seen: Optional[dict]) -> dict:
    """context: the review's InitialContext (or None); seen: {version: {path: [[a, b], ...]}} from the agent's result."""
    if context is None:
        return {"available": False}
    b = context.bundle
    seen = seen or {}
    shown = set(context.source_shown) if context.source_shown is not None else set(range(len(b.symbols)))
    line_counts = {f.path: f.line_count for f in (getattr(b, "changed_files", None) or []) if getattr(f, "line_count", None)}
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
        elif (s.change or "").startswith("FILE_") and not s.qualified_name and start is None \
                and any(_file_level(s, seen, line_counts)):
            how, reason = _file_level(s, seen, line_counts)
            if how:
                reviewed.append({**entry, "version": "base" if s.change == "FILE_DELETED" else "pr", "how": how})
            else:
                not_reviewed.append({**entry, "version": "base" if s.change == "FILE_DELETED" else "pr", "reason": reason})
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
