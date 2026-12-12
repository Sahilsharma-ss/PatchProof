"""
The Logic Agent's output: the `submit_review` tool schema the model fills in, and the stored finding.

The model never sets a finding's status. Every accepted finding is SUSPECTED: nothing was executed. VERIFIED is reserved for
execution-based verification (a later stage); this module cannot produce it.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Optional

CATEGORIES = ("wrong_condition", "boundary", "contract_mismatch", "missing_case", "state_or_order", "error_handling",
              "wrong_value", "control_flow", "other_logic")
SEVERITIES = ("critical", "high", "medium", "low")
CONFIDENCES = ("high", "medium")
PR_RELATIONS = ("introduced", "exposed")
VERSIONS = ("pr", "base")
FINDING_STATUS = "SUSPECTED"
MAX_FINDINGS = 20
MAX_EVIDENCE = 6
MAX_QUOTE_LINES = 40
TEXT_LIMITS = {"title": 160, "explanation": 2500, "trigger": 1200, "summary": 3000, "symbol": 300, "quote": 6000}

_EVIDENCE = {
    "type": "object",
    "properties": {
        "version": {"type": "string", "enum": list(VERSIONS)},
        "path": {"type": "string"},
        "start_line": {"type": "integer"},
        "end_line": {"type": "integer"},
        "quote": {"type": "string", "description": "The cited lines, copied verbatim from a source block you were shown."},
    },
    "required": ["version", "path", "start_line", "end_line", "quote"],
    "additionalProperties": False,
}

SUBMIT_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string", "description": "What you examined, what you concluded, and any material gaps."},
        "findings": {
            "type": "array",
            "description": "Logic bugs introduced or exposed by this pull request, each supported by evidence. May be empty.",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "category": {"type": "string", "enum": list(CATEGORIES)},
                    "severity": {"type": "string", "enum": list(SEVERITIES)},
                    "confidence": {"type": "string", "enum": list(CONFIDENCES)},
                    "pr_relation": {"type": "string", "enum": list(PR_RELATIONS)},
                    "symbol": {"type": "string", "description": "Qualified name of the symbol where the bug is."},
                    "path": {"type": "string"},
                    "start_line": {"type": "integer"},
                    "end_line": {"type": "integer"},
                    "explanation": {"type": "string", "description": "How the pull request introduced or exposed the bug."},
                    "trigger": {"type": "string", "description": "A concrete input or sequence that makes it go wrong."},
                    "evidence": {"type": "array", "items": _EVIDENCE},
                },
                "required": ["title", "category", "severity", "confidence", "pr_relation", "symbol", "path", "start_line",
                             "end_line", "explanation", "trigger", "evidence"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["summary", "findings"],
    "additionalProperties": False,
}


@dataclass
class Evidence:
    version: str
    path: str
    start_line: int
    end_line: int
    quote: str
    verified_lines: Optional[tuple[int, int]] = None      # where the quote was actually found in what the agent was shown


@dataclass
class Finding:
    id: str
    title: str
    category: str
    severity: str
    confidence: str
    pr_relation: str
    symbol: str
    path: str
    start_line: int
    end_line: int
    explanation: str
    trigger: str
    evidence: list[Evidence]
    status: str = FINDING_STATUS

    def to_dict(self) -> dict:
        d = asdict(self)
        for e in d["evidence"]:
            e["verified_lines"] = list(e["verified_lines"]) if e["verified_lines"] else None
        return d


@dataclass
class Rejected:
    title: str
    reasons: list[str]
    raw: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"title": self.title, "reasons": self.reasons, "raw": self.raw}
