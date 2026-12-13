"""
Evidence checking: a finding is accepted only if its quotes are source the agent was actually shown in this review.

`SeenSources` records every source block that reached the model (the initial context and tool results), by version ("pr" or
"base"), path and line numbers. `review_submission` validates a `submit_review` call: schema-level rules the API's strict mode
does not express (lengths, counts, ranges), then for every evidence item that its quote occurs, line by line and in order,
inside a block shown for that version and path (whitespace at line ends and indentation width are ignored; content is not).
A finding fails if any quote cannot be found, if no evidence is from the pull request version, or if it is not tied to the
pull request. The check is mechanical: it cannot prove a finding right, but it rejects findings about code nobody looked at,
invented lines, and claims resting only on the base version.

Other agents reuse it: `check_finding(..., categories=...)` with their own categories, `check_evidence_item` for extra quoted
items (the Security Agent's attack path), and `review_submission(..., check=..., build=...)` with their own finding type.
"""
from __future__ import annotations

import re
from typing import Callable, Iterable, Optional

from .schemas import (CATEGORIES, CONFIDENCES, MAX_EVIDENCE, MAX_FINDINGS, MAX_QUOTE_LINES, PR_RELATIONS, SEVERITIES,
                      TEXT_LIMITS, VERSIONS, Evidence, Finding, Rejected)

_WS = re.compile(r"\s+")
LINE_TOLERANCE = 3              # cited line numbers may be off by this much from where the quote really is


def _norm(line: str) -> str:
    return _WS.sub(" ", line).strip()


class SeenSources:
    def __init__(self):
        self._blocks: dict[tuple[str, str], list[tuple[int, list[str]]]] = {}

    def add(self, version: str, path: str, start_line: int, text: Optional[str]) -> None:
        if not text or not path or start_line is None:
            return
        self._blocks.setdefault((version, path), []).append((int(start_line), text.splitlines()))

    def copy(self) -> "SeenSources":
        c = SeenSources()
        c._blocks = {k: list(v) for k, v in self._blocks.items()}
        return c

    def covers(self, version: str, path: str, first: int, last: int, text: Optional[str] = None) -> bool:
        """True when every line first..last was shown (in one block or several adjacent ones). With `text` (those lines),
        lines that were not shown but are blank do not count: the blank lines between two shown symbols add nothing."""
        spans = self.spans().get(version, {}).get(path, [])
        lines = text.splitlines() if text is not None else None
        for n in range(first, last + 1):
            if any(a <= n <= b for a, b in spans):
                continue
            if lines is not None and 0 <= n - first < len(lines) and not lines[n - first].strip():
                continue
            return False
        return True

    def paths(self) -> list[str]:
        return sorted({p for _, p in self._blocks})

    def spans(self, max_paths: int = 500) -> dict:
        """{version: {path: [[first, last], ...]}}: merged line ranges shown, for coverage (bounded, JSON-serializable)."""
        out: dict = {}
        for (version, path), blocks in sorted(self._blocks.items())[:max_paths]:
            ranges = sorted((s, s + max(len(lines), 1) - 1) for s, lines in blocks)
            merged: list[list[int]] = []
            for a, b in ranges:
                if merged and a <= merged[-1][1] + 1:
                    merged[-1][1] = max(merged[-1][1], b)
                else:
                    merged.append([a, b])
            out.setdefault(version, {})[path] = merged
        return out

    def locate(self, version: str, path: str, quote: str) -> Optional[tuple[int, int]]:
        """(first, last) line numbers where the quote's non-blank lines occur consecutively, or None."""
        want = [_norm(x) for x in quote.splitlines() if _norm(x)]
        if not want:
            return None
        for start, lines in self._blocks.get((version, path), []):
            normed = [_norm(x) for x in lines]
            idx = [i for i, x in enumerate(normed) if x]                     # skip blank lines inside the block too
            seq = [normed[i] for i in idx]
            for k in range(len(seq) - len(want) + 1):
                if seq[k:k + len(want)] == want:
                    return start + idx[k], start + idx[k + len(want) - 1]
        return None


def _text(obj: dict, key: str, problems: list[str]) -> str:
    v = obj.get(key)
    if not isinstance(v, str) or not v.strip():
        problems.append(f"{key} is missing")
        return ""
    if len(v) > TEXT_LIMITS.get(key, 10_000):
        problems.append(f"{key} is longer than {TEXT_LIMITS[key]} characters")
    return v.strip()


def _enum(obj: dict, key: str, allowed: Iterable[str], problems: list[str]) -> str:
    v = obj.get(key)
    if v not in allowed:
        problems.append(f"{key} must be one of {', '.join(allowed)}")
    return v


def _line(obj: dict, key: str, problems: list[str], owner: str = "") -> int:
    v = obj.get(key)
    if v is None:
        problems.append(f"{owner}{key} is missing")
        return 0
    if isinstance(v, bool) or not isinstance(v, int) or v < 1:
        problems.append(f"{owner}{key} must be a positive line number")
        return 0
    return v


def check_evidence_item(e, seen: SeenSources, label: str) -> tuple[Optional[Evidence], list[str]]:
    """One quoted item (version, path, lines, quote) against the source shown in this review. Problems are prefixed by `label`."""
    if not isinstance(e, dict):
        return None, [f"{label} must be an object"]
    ep: list[str] = []
    version = _enum(e, "version", VERSIONS, ep)
    path = _text(e, "path", ep)
    quote = e.get("quote") if isinstance(e.get("quote"), str) else ""
    if not quote.strip():
        ep.append("quote is missing")
    elif len(quote) > TEXT_LIMITS["quote"] or len(quote.splitlines()) > MAX_QUOTE_LINES:
        ep.append(f"quote is longer than {MAX_QUOTE_LINES} lines")
    s, en = _line(e, "start_line", ep), _line(e, "end_line", ep)
    found = None
    if not ep:
        found = seen.locate(version, path, quote)
        if found is None:
            ep.append(f"the quote was not found in any {version} source of {path} shown in this review")
        elif not (s - LINE_TOLERANCE <= found[0] and found[1] <= max(en, s) + LINE_TOLERANCE):
            ep.append(f"the quote is at lines {found[0]}-{found[1]}, not at the cited lines {s}-{en}")
    return Evidence(version=version, path=path, start_line=s, end_line=en, quote=quote, verified_lines=found), \
        [f"{label}: {x}" for x in ep]


def check_finding(raw: dict, seen: SeenSources, *, categories: Iterable[str] = CATEGORIES) -> tuple[Optional[dict], list[str]]:
    p: list[str] = []
    if not isinstance(raw, dict):
        return None, ["a finding must be an object"]
    f = {k: _text(raw, k, p) for k in ("title", "symbol", "path", "explanation", "trigger")}
    f["category"] = _enum(raw, "category", tuple(categories), p)
    f["severity"] = _enum(raw, "severity", SEVERITIES, p)
    f["confidence"] = _enum(raw, "confidence", CONFIDENCES, p)
    f["pr_relation"] = _enum(raw, "pr_relation", PR_RELATIONS, p)
    # the finding's own range (next to path), not an evidence item's: say so, a model that left it out (L4: gemini-3.5-flash-
    # lite, bug02) resubmitted the same finding three times when told only "end_line must be a positive line number"
    own = "the finding's own "
    f["start_line"], f["end_line"] = _line(raw, "start_line", p, own), _line(raw, "end_line", p, own)
    if f["start_line"] and f["end_line"] and f["end_line"] < f["start_line"]:
        p.append("end_line is before start_line")
    ev_raw = raw.get("evidence")
    if not isinstance(ev_raw, list) or not ev_raw:
        p.append("at least one evidence item is required")
        ev_raw = []
    if len(ev_raw) > MAX_EVIDENCE:
        p.append(f"at most {MAX_EVIDENCE} evidence items")
    evidence = []
    for i, e in enumerate(ev_raw[:MAX_EVIDENCE], 1):
        item, ep = check_evidence_item(e, seen, f"evidence {i}")
        p.extend(ep)
        if item is not None:
            evidence.append(item)
    if evidence and not any(e.version == "pr" for e in evidence):
        p.append("at least one evidence item must be from the pull request version (version 'pr')")
    if f["path"] and evidence and not any(e.path == f["path"] for e in evidence):
        p.append("no evidence item is from the finding's own path")
    f["evidence"] = evidence
    return f, p


_check_finding = check_finding                  # the name the Logic Agent's tests know


def _logic_finding(f: dict, n: int) -> Finding:
    return Finding(id=f"L{n}", **f)


def review_submission(args: dict, seen: SeenSources, *, check: Callable = check_finding,
                      build: Callable[[dict, int], Finding] = _logic_finding) -> tuple[Optional[str], list, list[Rejected], list[str]]:
    """
    -> (summary, accepted findings, rejected findings, problems with the submission itself).
    A submission with problems of its own (no summary, too many findings) is refused as a whole; otherwise each finding is
    accepted or rejected on its own.
    """
    problems: list[str] = []
    if not isinstance(args, dict):
        return None, [], [], ["submit_review needs an object with summary and findings"]
    summary = args.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        problems.append("summary is missing")
    elif len(summary) > TEXT_LIMITS["summary"]:
        problems.append(f"summary is longer than {TEXT_LIMITS['summary']} characters")
    raw = args.get("findings")
    if not isinstance(raw, list):
        problems.append("findings must be a list (empty when you found no bug)")
        raw = []
    if len(raw) > MAX_FINDINGS:
        problems.append(f"at most {MAX_FINDINGS} findings")
    if problems:
        return None, [], [], problems
    accepted, rejected = [], []
    for item in raw:
        f, p = check(item, seen)
        if p:
            title = item.get("title") if isinstance(item, dict) and isinstance(item.get("title"), str) else "(untitled)"
            rejected.append(Rejected(title=title[:160], reasons=p, raw=item if isinstance(item, dict) else {}))
        else:
            accepted.append(build(f, len(accepted) + 1))
    return summary.strip(), accepted, rejected, []
