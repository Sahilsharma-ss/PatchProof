"""
A finding as it is validated and stored (L3), independent of which agent produced it.

Statuses (docs/30 §L3):
  SUSPECTED           produced by a model; its location and at least one pull-request evidence item were re-read at the pins
                      and say what the model quoted. Nothing was executed, so this is the highest status produced today.
  REJECTED_EVIDENCE   kept for the record, never reported as a finding: the cited code does not exist, is not at the cited lines,
                      does not say what was quoted, or could not be re-read (the reason says which).
  VERIFIED            reserved for execution-based verification (a reproducing test fails on the PR and passes on base). No
                      code in this package produces it.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Optional

SUSPECTED = "SUSPECTED"
REJECTED_EVIDENCE = "REJECTED_EVIDENCE"
VERIFIED = "VERIFIED"
STATUSES = (SUSPECTED, REJECTED_EVIDENCE, VERIFIED)

SEVERITY_RANK = {"critical": 4, "high": 3, "medium": 2, "low": 1}
CONFIDENCE_RANK = {"high": 2, "medium": 1}


@dataclass
class EvidenceCheck:
    version: str
    path: str
    start_line: int
    end_line: int
    quote: str
    valid: bool = False
    problem: Optional[str] = None                     # why it is not valid; None when valid
    verified_lines: Optional[list[int]] = None        # [first, last] where the quote really is at the pins

    def key(self) -> tuple:
        return (self.version, self.path, self.start_line, self.end_line, self.quote.strip())


@dataclass
class FindingRecord:
    local_id: str                                     # the agent's id ("L1"), or several joined when merged
    agent: str
    title: str
    category: str
    severity: str
    confidence: str
    pr_relation: Optional[str]
    symbol: Optional[str]
    path: str
    start_line: int
    end_line: int
    explanation: str
    trigger: Optional[str]
    evidence: list[EvidenceCheck]
    status: str = REJECTED_EVIDENCE                   # only the validator promotes a finding to SUSPECTED
    version: str = "pr"                               # layer the location was checked in
    location_problem: Optional[str] = None
    affected_symbols: list[dict] = field(default_factory=list)    # [{symbol_id, qualified_name, version}] that exist at the pins
    rejection_reasons: list[str] = field(default_factory=list)
    merged_from: list[str] = field(default_factory=list)
    merged_titles: list[str] = field(default_factory=list)

    @property
    def dedup_key(self) -> str:
        return f"{self.path}|{self.category}"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["dedup_key"] = self.dedup_key
        return d
