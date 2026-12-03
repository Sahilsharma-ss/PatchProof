"""What a lookup concluded (Outcome) and how it becomes a stored Resolution. Shared by import and call resolution."""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Optional

from ..types import Candidate, EvidenceBuilder, MAX_CANDIDATES, Resolution


@dataclass
class Outcome:
    kind: str                        # LINK | EXTERNAL | UNRESOLVED | AMBIGUOUS | NOTFOUND | INSTANCES
    # INSTANCES: a value that is an instance of one of several internal classes (`candidates`), never a call target
    method: str = "from_member"
    file_id: Optional[uuid.UUID] = None
    symbol_id: Optional[uuid.UUID] = None
    member_kind: Optional[str] = None    # LINK: what the name denotes: "symbol" | "module" | "variable"
    reason: Optional[str] = None
    candidates: list[Candidate] = field(default_factory=list)
    external: Optional[dict] = None
    unknown_wildcard: bool = False   # NOTFOUND only: a wildcard import of unknown content could provide the name


def make_resolution(o: Outcome, ev: EvidenceBuilder, *, links_files: bool = True) -> Resolution:
    """
    Turn an outcome into a Resolution. A link caps at INFERRED when any caveat of `ev` says so or a file that was
    read is not fully PARSED. `links_files=False` is for calls, which link to a symbol only.
    """
    ev.method = o.method
    if o.kind == "NOTFOUND":                                # only reachable through a bug; never silently linked
        o = Outcome("UNRESOLVED", o.method, reason="member_not_found")
    if o.kind == "INSTANCES":                               # a value, not something a reference can link to
        o = Outcome("UNRESOLVED", o.method, reason="callable_value")
    if o.kind == "LINK" and not links_files and o.symbol_id is None:
        o = Outcome("UNRESOLVED", o.method, reason="unsupported_construct")
    statuses = ev.consulted_statuses()
    if o.kind == "LINK":
        if "PARTIAL" in statuses:
            ev.downgrade("partial_file")
        if statuses & {"FAILED", "UNSUPPORTED", "SKIPPED"}:
            ev.downgrade("failed_file")
        return Resolution(ev.status_if_linked(), o.method, ev.build(),
                          target_file_id=o.file_id if links_files else None, target_symbol_id=o.symbol_id)
    if o.kind == "EXTERNAL":
        ev.external(**(o.external or {}))
        return Resolution("EXTERNAL", o.method, ev.build())
    if o.kind == "AMBIGUOUS":
        cands = sorted(o.candidates, key=lambda c: (str(c.file_id or ""), str(c.symbol_id or "")))
        return Resolution("AMBIGUOUS", o.method, ev.build(), reason=o.reason, candidates=tuple(cands[:MAX_CANDIDATES]),
                          candidate_count=len(cands))
    return Resolution("UNRESOLVED", o.method, ev.build(), reason=o.reason)
