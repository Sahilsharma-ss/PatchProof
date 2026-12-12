"""
Validation of findings at the pins (docs/30 §L3). The model's word is never taken for a location.

The agent (L2) already refused evidence it had not been shown; this second, independent check re-reads the repository itself in a
FRESH pinned read transaction (same head sha and base generation as the review) through the retrieval layer, so it uses the same
authorization and the same commit pinning as every other read:

  * location: the file exists in the version's layer and the cited lines are inside it;
  * each evidence item: the file exists, the lines are inside it, and the quote occurs within the cited lines (± LINE_TOLERANCE,
    whitespace-normalized, with the matcher L2 uses: `SeenSources.locate`);
  * the finding's symbol: resolved to symbol ids that exist in that layer (not found ⇒ no ids; this alone rejects nothing);
  * SUSPECTED needs a valid location and at least one valid evidence item from the pull request version; otherwise the finding
    is kept as REJECTED_EVIDENCE with the reasons.

Findings the agent itself rejected (`rejected_findings`) are kept too, as REJECTED_EVIDENCE with the agent's reasons, so the
record shows what the model claimed and why it was not reported.
"""
from __future__ import annotations

import logging
from typing import Iterable, Optional

from app.agents.context.pinned import PinnedPr, PinnedView
from app.agents.core.errors import StaleSnapshot
from app.agents.logic.evidence import LINE_TOLERANCE, SeenSources
from app.retrieval import RetrievalError
from app.retrieval.errors import NotFound, SourceUnavailable

from .records import REJECTED_EVIDENCE, SUSPECTED, EvidenceCheck, FindingRecord

logger = logging.getLogger(__name__)

_WHOLE_FILE_LINES = 2000                   # read a file once when it fits in one slice (the retrieval layer's own cap)


def _int(v, default: int = 0) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) else default


def _str(v) -> Optional[str]:
    return v.strip() if isinstance(v, str) and v.strip() else None


class _Reader:
    """Cached reads of one validation pass: one whole-file read per (version, path) when the file fits in one slice."""

    def __init__(self, view: PinnedView):
        self._view = view
        self._files: dict[tuple[str, str], object] = {}
        self._symbols: dict[tuple[str, str], list] = {}

    def _svc(self, version: str):
        return self._view.pr if version == "pr" else self._view.base

    def file(self, version: str, path: str):
        """-> (lines, total_lines, first_line, complete) or raises RetrievalError."""
        key = (version, path)
        if key not in self._files:
            try:
                s = self._svc(version).get_file_source(path).data
                self._files[key] = (s.text.splitlines(), s.total_lines, s.start_line, not s.truncated)
            except RetrievalError as e:
                self._files[key] = e
        got = self._files[key]
        if isinstance(got, RetrievalError):
            raise got
        return got

    def window(self, version: str, path: str, start: int, end: int):
        """-> (first_line, lines) covering [start, end] as far as the file goes."""
        lines, total, first, complete = self.file(version, path)
        if complete:
            lo, hi = max(1, start), min(total, end)
            return lo, lines[lo - first:hi - first + 1]
        s = self._svc(version).get_file_source(path, start_line=max(1, start), end_line=max(start, end)).data
        return s.start_line, s.text.splitlines()

    def symbols(self, version: str, path: str) -> list:
        key = (version, path)
        if key not in self._symbols:
            try:
                self._symbols[key] = list(self._svc(version).list_file_symbols(path).data.symbols)
            except RetrievalError:
                self._symbols[key] = []
        return self._symbols[key]


def _problem(e: RetrievalError, version: str, path: str) -> str:
    if isinstance(e, NotFound):
        return f"{path} does not exist in the {version} version"
    if isinstance(e, SourceUnavailable):
        return f"{version} source of {path} could not be read ({e.details.get('reason') or e.code})"
    return f"{version} {path} could not be read ({e.code})"


def _check_lines(reader: _Reader, version: str, path: str, start: int, end: int) -> Optional[str]:
    """None when the file exists in that version and [start, end] lies inside it; otherwise the problem."""
    if start < 1 or end < start:
        return f"invalid line range {start}-{end}"
    try:
        _, total, _, _ = reader.file(version, path)
    except RetrievalError as e:
        return _problem(e, version, path)
    if end > total:
        return f"lines {start}-{end} are outside {path} ({version}), which has {total} lines"
    return None


def check_evidence(reader: _Reader, item: dict) -> EvidenceCheck:
    version = item.get("version") if item.get("version") in ("pr", "base") else "pr"
    e = EvidenceCheck(version=version, path=_str(item.get("path")) or "", start_line=_int(item.get("start_line")),
                      end_line=_int(item.get("end_line")), quote=item.get("quote") if isinstance(item.get("quote"), str) else "")
    if item.get("version") not in ("pr", "base"):
        e.problem = "version must be 'pr' or 'base'"
        return e
    if not e.path or not e.quote.strip():
        e.problem = "path and quote are required"
        return e
    e.problem = _check_lines(reader, version, e.path, e.start_line, e.end_line)
    if e.problem:
        return e
    try:
        first, lines = reader.window(version, e.path, e.start_line - LINE_TOLERANCE, e.end_line + LINE_TOLERANCE)
    except RetrievalError as err:
        e.problem = _problem(err, version, e.path)
        return e
    seen = SeenSources()                                    # the L2 matcher, over what the repository says at the pins
    seen.add(version, e.path, first, "\n".join(lines))
    found = seen.locate(version, e.path, e.quote)
    if found is None:
        e.problem = f"the quote is not in {e.path} ({version}) at lines {e.start_line}-{e.end_line}"
        return e
    e.valid, e.verified_lines = True, [found[0], found[1]]
    return e


def _affected(reader: _Reader, version: str, path: str, symbol: Optional[str]) -> list[dict]:
    if not symbol:
        return []
    want = symbol.strip()
    out = []
    for s in reader.symbols(version, path):
        q = s.qualified_name or ""
        if q == want or s.name == want or q.endswith("." + want) or q.endswith("::" + want):
            out.append({"symbol_id": s.symbol_id, "qualified_name": q, "version": version})
    exact = [x for x in out if x["qualified_name"] == want]
    return (exact or out)[:5]


def _base_record(raw: dict, agent: str, local_id: str) -> FindingRecord:
    return FindingRecord(
        local_id=local_id, agent=agent, title=(_str(raw.get("title")) or "(untitled)")[:300],
        category=_str(raw.get("category")) or "other_logic", severity=_str(raw.get("severity")) or "low",
        confidence=_str(raw.get("confidence")) or "medium", pr_relation=_str(raw.get("pr_relation")),
        symbol=_str(raw.get("symbol")), path=_str(raw.get("path")) or "", start_line=_int(raw.get("start_line")),
        end_line=_int(raw.get("end_line")), explanation=_str(raw.get("explanation")) or "", trigger=_str(raw.get("trigger")),
        evidence=[])


def validate_one(reader: _Reader, raw: dict, agent: str, local_id: str, prior_reasons: Iterable[str] = ()) -> FindingRecord:
    f = _base_record(raw, agent, local_id)
    items = raw.get("evidence") if isinstance(raw.get("evidence"), list) else []
    f.evidence = [check_evidence(reader, it) for it in items if isinstance(it, dict)]
    # The location is in the pull request version, unless the only evidence for that file is from base (removed code).
    on_path = [e for e in f.evidence if e.path == f.path]
    f.version = "base" if on_path and all(e.version == "base" for e in on_path) else "pr"
    if not f.path:
        f.location_problem = "the finding has no path"
    else:
        f.location_problem = _check_lines(reader, f.version, f.path, f.start_line, max(f.end_line, f.start_line))
        if f.end_line < f.start_line and not f.location_problem:
            f.location_problem = "end_line is before start_line"
    if f.path and not f.location_problem:
        f.affected_symbols = _affected(reader, f.version, f.path, f.symbol)

    reasons = list(prior_reasons)
    if f.location_problem:
        reasons.append(f"location: {f.location_problem}")
    for i, e in enumerate(f.evidence, 1):
        if not e.valid:
            reasons.append(f"evidence {i}: {e.problem}")
    if not any(e.valid and e.version == "pr" for e in f.evidence):
        reasons.append("no evidence from the pull request version could be confirmed at the pins")
    blocking = bool(prior_reasons) or bool(f.location_problem) or not any(e.valid and e.version == "pr" for e in f.evidence)
    f.status = REJECTED_EVIDENCE if blocking else SUSPECTED
    # Invalid items of an otherwise valid finding are recorded (with valid = false) but do not reject it.
    f.rejection_reasons = reasons if blocking else []
    return f


def validate_findings(pinned: PinnedPr, *, agent: str, findings: list[dict],
                      rejected: list[dict] = ()) -> list[FindingRecord]:
    """
    Re-read every cited location at the pins. `findings` are the agent's accepted findings (dicts in the L2 shape); `rejected`
    are {title, reasons, raw} entries the agent refused. Raises StaleSnapshot when the pinned layer can no longer be read.
    """
    out: list[FindingRecord] = []
    with pinned.read() as view:
        reader = _Reader(view)
        for i, raw in enumerate(findings, 1):
            if isinstance(raw, dict):
                out.append(validate_one(reader, raw, agent, _str(raw.get("id")) or f"L{i}"))
        for j, r in enumerate(rejected, 1):
            if not isinstance(r, dict):
                continue
            raw = r.get("raw") if isinstance(r.get("raw"), dict) else {}
            if not raw.get("title") and r.get("title"):
                raw = {**raw, "title": r["title"]}
            reasons = [f"refused by the agent: {x}" for x in (r.get("reasons") or [])][:10] or ["refused by the agent"]
            out.append(validate_one(reader, raw, agent, f"R{j}", prior_reasons=reasons))
    return out


def unvalidated(agent: str, findings: list[dict], rejected: list[dict], reason: str) -> list[FindingRecord]:
    """Records for findings that could not be re-read at all (e.g. the layer moved): kept, never reported."""
    out = []
    for i, raw in enumerate([*findings, *[r.get("raw") or {"title": r.get("title")} for r in rejected if isinstance(r, dict)]], 1):
        if not isinstance(raw, dict):
            continue
        f = _base_record(raw, agent, _str(raw.get("id")) or f"L{i}")
        f.evidence = [EvidenceCheck(version=e.get("version") or "pr", path=_str(e.get("path")) or "",
                                    start_line=_int(e.get("start_line")), end_line=_int(e.get("end_line")),
                                    quote=e.get("quote") if isinstance(e.get("quote"), str) else "",
                                    problem=f"not checked: {reason}")
                      for e in (raw.get("evidence") or []) if isinstance(e, dict)]
        f.rejection_reasons = [f"could not be validated at the pins ({reason})"]
        out.append(f)
    return out


