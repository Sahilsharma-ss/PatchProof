"""Language-independent result types: Resolution, Candidate, evidence (design doc 08, sections 3, 6, 7)."""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Any, Optional

from database.enums import RESOLUTIONS

LINKED = ("EXACT", "INFERRED")
ATTEMPTED = tuple(s for s in RESOLUTIONS if s != "PENDING")

# Why a reference is UNRESOLVED or AMBIGUOUS (design doc 08, section 6). Stored in `reason_code` (no CHECK: the
# column is free text so a language can add reasons without a migration). COMMON reasons are shared vocabulary that
# every language resolver may use and that coverage reports group by; a language registers extra reasons for
# constructs only it has (see `register_reasons`), never by editing this tuple.
COMMON_REASONS = (
    "dynamic_callee", "untyped_receiver", "callable_value", "rebound", "name_not_found", "member_not_found",
    "module_not_found", "module_incomplete", "module_failed", "partial_file", "wildcard_unknown", "external_base",
    "mro_incomplete", "import_unresolved", "cycle", "depth_limit", "conditional_definitions", "multiple_roots",
    "multiple_providers", "union_type", "unsupported_construct", "unparseable_expression",
)
_extra_reasons: dict[str, tuple[str, ...]] = {}


def register_reasons(owner: str, reasons: tuple[str, ...]) -> None:
    """A language adds reason codes of its own. A code may not clash with a common one or another owner's."""
    taken = set(COMMON_REASONS) | {r for o, rs in _extra_reasons.items() if o != owner for r in rs}
    clash = taken & set(reasons)
    if clash:
        raise ValueError(f"reason code(s) already defined: {sorted(clash)}")
    _extra_reasons[owner] = tuple(reasons)


def known_reasons() -> frozenset[str]:
    return frozenset(COMMON_REASONS).union(*_extra_reasons.values())


EVIDENCE_VERSION = 1
MAX_STEPS = 12
MAX_CONSULTED = 12
MAX_CANDIDATES = 10
MAX_EVIDENCE_BYTES = 2048


@dataclass(frozen=True)
class Candidate:
    """One proven alternative of an AMBIGUOUS reference. Exactly one of file_id / symbol_id is set."""
    file_id: Optional[uuid.UUID] = None
    symbol_id: Optional[uuid.UUID] = None
    reason: Optional[str] = None

    def __post_init__(self):
        if (self.file_id is None) == (self.symbol_id is None):
            raise ValueError("a candidate names exactly one of file_id / symbol_id")


@dataclass(frozen=True)
class Resolution:
    status: str
    method: str
    evidence: dict
    target_file_id: Optional[uuid.UUID] = None
    target_symbol_id: Optional[uuid.UUID] = None
    reason: Optional[str] = None
    candidates: tuple[Candidate, ...] = ()
    candidate_count: Optional[int] = None

    def __post_init__(self):
        if self.status not in ATTEMPTED:
            raise ValueError(f"a resolution has an attempted status, not {self.status!r}")
        linked = self.status in LINKED
        has_target = self.target_file_id is not None or self.target_symbol_id is not None
        if linked != has_target:
            raise ValueError("a target is present exactly when the status is EXACT or INFERRED")
        if self.status in ("UNRESOLVED", "AMBIGUOUS"):
            if self.reason not in known_reasons():
                raise ValueError(f"{self.status} needs a registered reason code, got {self.reason!r}")
        if self.status == "AMBIGUOUS":
            if len(self.candidates) < 2:
                raise ValueError("AMBIGUOUS needs at least two candidates")
            if len(self.candidates) > MAX_CANDIDATES:
                raise ValueError(f"at most {MAX_CANDIDATES} candidates are stored")
            if self.candidate_count is None or self.candidate_count < len(self.candidates):
                raise ValueError("candidate_count must be the true number of alternatives")
        elif self.candidates:
            raise ValueError("only AMBIGUOUS carries candidates")
        if not isinstance(self.evidence, dict) or self.evidence.get("method") != self.method:
            raise ValueError("evidence is an object whose 'method' equals the resolution method")
        if len(json.dumps(self.evidence, separators=(",", ":"))) > MAX_EVIDENCE_BYTES:
            raise ValueError("evidence too large; build it with EvidenceBuilder")


class EvidenceBuilder:
    """
    Collects proof steps, caveats and the files consulted, and renders a small deterministic dict
    (no ids, no timestamps: the same facts always give the same evidence, so a re-run changes nothing).
    A caveat added with `downgrade` caps the status at INFERRED.
    """

    def __init__(self, method: str):
        self.method = method
        self._steps: list[dict] = []
        self._caveats: set[str] = set()
        self._downgrades: set[str] = set()
        self._consulted: dict[str, str] = {}        # path -> parse status of the file that was read
        self._external: Optional[dict] = None
        self._details: dict[str, Any] = {}
        self._target_key: Optional[dict] = None

    def step(self, kind: str, **fields: Any) -> "EvidenceBuilder":
        self._steps.append({"k": kind, **{k: v for k, v in fields.items() if v is not None}})
        return self

    def caveat(self, text: str) -> "EvidenceBuilder":
        self._caveats.add(text)
        return self

    def downgrade(self, text: str) -> "EvidenceBuilder":
        self._caveats.add(text)
        self._downgrades.add(text)
        return self

    def consulted(self, path: str, status: str = "PARSED") -> "EvidenceBuilder":
        """Record that a file's facts were read. A file that is not fully PARSED limits what can be proven."""
        if self._consulted.get(path, "PARSED") == "PARSED":
            self._consulted[path] = status
        return self

    def consulted_statuses(self) -> set[str]:
        return set(self._consulted.values())

    def external(self, **fields: Any) -> "EvidenceBuilder":
        self._external = fields
        return self

    def target_key(self, path: str, qualified_name: Optional[str] = None) -> "EvidenceBuilder":
        self._target_key = {"path": path, **({"qualified_name": qualified_name} if qualified_name else {})}
        return self

    @property
    def downgraded(self) -> bool:
        return bool(self._downgrades)

    def status_if_linked(self) -> str:
        return "INFERRED" if self._downgrades else "EXACT"

    def detail(self, **fields: Any) -> "EvidenceBuilder":
        """Free-form structured facts of the result (e.g. `overridden_in`); kept small by the size cap."""
        self._details.update({k: v for k, v in fields.items() if v is not None})
        return self

    def merge(self, other: "EvidenceBuilder") -> "EvidenceBuilder":
        """Adopt the steps and facts of a sub-resolution (for example a re-export chain)."""
        self._steps.extend(other._steps)
        self._caveats |= other._caveats
        self._downgrades |= other._downgrades
        self._details.update(other._details)
        for p, st in other._consulted.items():
            self.consulted(p, st)
        return self

    def build(self) -> dict:
        steps = list(self._steps)
        incomplete = sorted(p for p, st in self._consulted.items() if st != "PARSED")
        consulted = sorted(self._consulted)
        doc: dict[str, Any] = {"v": EVIDENCE_VERSION, "method": self.method}
        if len(steps) > MAX_STEPS:
            omitted = len(steps) - (MAX_STEPS - 1)
            steps = steps[: MAX_STEPS - 1] + [{"k": "truncated", "omitted": omitted}]
        doc["steps"] = steps
        if self._caveats:
            doc["caveats"] = sorted(self._caveats)
        if self._external:
            doc["external"] = self._external
        if self._details:
            doc["details"] = self._details
        if self._target_key:
            doc["target_key"] = self._target_key
        doc["completeness"] = {"consulted": consulted[:MAX_CONSULTED], "consulted_count": len(consulted),
                               "incomplete": incomplete[:MAX_CONSULTED]}
        while len(json.dumps(doc, separators=(",", ":"))) > MAX_EVIDENCE_BYTES and len(doc["steps"]) > 1:
            doc["steps"] = doc["steps"][:-2] + [{"k": "truncated", "omitted": 1}]
        return doc


# ---------------------------------------------------------------------------- class hierarchy (language-independent)

HIERARCHY_EDGE_TYPES = ("INHERITS", "IMPLEMENTS", "OVERRIDES")


@dataclass(frozen=True)
class BaseResolution:
    """
    What one base-class (or implemented-interface) reference of a class denotes. Same semantics as a call:
    EXACT/INFERRED link to the base class symbol, EXTERNAL for a base outside the repository, AMBIGUOUS/UNRESOLVED
    otherwise. `relation` is the edge type stored when linked (INHERITS, IMPLEMENTS).
    """
    class_symbol_id: uuid.UUID
    index: int                       # position in the class header
    text: str                        # the base exactly as written
    line: Optional[int]
    relation: str
    resolution: Resolution

    def __post_init__(self):
        if self.relation not in HIERARCHY_EDGE_TYPES:
            raise ValueError(f"unknown relation {self.relation!r}")
        if self.resolution.target_file_id is not None:
            raise ValueError("a base resolution links to a class symbol, never to a file")


@dataclass(frozen=True)
class OverrideEdge:
    """`method_id` overrides `overridden_id` (found in a proven ancestor class)."""
    method_id: uuid.UUID
    overridden_id: uuid.UUID
    status: str                      # EXACT | INFERRED
    method: str
    evidence: dict
    line: Optional[int] = None

    def __post_init__(self):
        if self.status not in LINKED:
            raise ValueError("an override edge is EXACT or INFERRED")
        if self.method_id == self.overridden_id:
            raise ValueError("a method cannot override itself")
        if len(json.dumps(self.evidence, separators=(",", ":"))) > MAX_EVIDENCE_BYTES:
            raise ValueError("evidence too large")


@dataclass
class HierarchyResult:
    bases: list[BaseResolution] = field(default_factory=list)
    overrides: list[OverrideEdge] = field(default_factory=list)


# ---------------------------------------------------------------------------- derived symbol-to-symbol edges

#: relationship types a resolver may derive besides the class-hierarchy ones (stored in `relationships`)
DERIVED_EDGE_TYPES = ("STYLES", "STYLES_JSX")


@dataclass(frozen=True)
class DerivedEdge:
    """`source_id` -> `target_id` of type `relation`: a CSS selector statically matches an HTML/JSX element ..."""
    source_id: uuid.UUID
    target_id: uuid.UUID
    relation: str
    status: str                      # EXACT | INFERRED
    method: str
    evidence: dict
    line: Optional[int] = None

    def __post_init__(self):
        if self.relation not in DERIVED_EDGE_TYPES:
            raise ValueError(f"unknown derived relation {self.relation!r}")
        if self.status not in LINKED:
            raise ValueError("a derived edge is EXACT or INFERRED")
        if self.source_id == self.target_id:
            raise ValueError("an edge needs two different entities")
        if len(json.dumps(self.evidence, separators=(",", ":"))) > MAX_EVIDENCE_BYTES:
            raise ValueError("evidence too large")


@dataclass
class EdgeResult:
    edges: list[DerivedEdge] = field(default_factory=list)
