"""
L3 after an agent run: validate its findings at the pins, deduplicate, compute coverage. Agent-independent: it reads the
findings from the outcome's `result` (the L2 shape: `findings`, `rejected_findings`, `seen`), so any later agent that reports
findings the same way gets the same treatment.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Optional

from app.agents.context.pinned import PinnedPr
from app.agents.core.errors import StaleSnapshot
from app.retrieval import RetrievalError

from .coverage import compute_coverage
from .dedupe import dedupe
from .records import REJECTED_EVIDENCE, SUSPECTED, FindingRecord
from .validate import unvalidated, validate_findings

logger = logging.getLogger(__name__)


@dataclass
class FindingsReport:
    records: list[FindingRecord] = field(default_factory=list)
    validation: dict = field(default_factory=dict)
    coverage: dict = field(default_factory=dict)

    @property
    def suspected(self) -> int:
        return sum(1 for r in self.records if r.status == SUSPECTED)

    @property
    def rejected(self) -> int:
        return sum(1 for r in self.records if r.status == REJECTED_EVIDENCE)


def has_findings(result) -> bool:
    return isinstance(result, dict) and isinstance(result.get("findings"), list)


def process_findings(pinned: PinnedPr, context, agent: str, result: dict) -> FindingsReport:
    findings = [f for f in result.get("findings") or [] if isinstance(f, dict)]
    rejected = [r for r in result.get("rejected_findings") or [] if isinstance(r, dict)]
    report = FindingsReport(coverage=compute_coverage(context, result.get("seen")))
    try:
        checked = validate_findings(pinned, agent=agent, findings=findings, rejected=rejected)
        status, reason = "CHECKED", None
    except StaleSnapshot as e:
        checked, status, reason = unvalidated(agent, findings, rejected, e.code), "NOT_RUN", e.code
    except RetrievalError as e:
        logger.warning("findings validation failed: %s", e.code)
        checked, status, reason = unvalidated(agent, findings, rejected, e.code), "NOT_RUN", e.code
    before = sum(1 for r in checked if r.status == SUSPECTED)
    report.records = dedupe(checked)
    report.validation = {"status": status, "reason": reason, "submitted": len(findings), "agent_rejected": len(rejected),
                         "suspected": report.suspected, "rejected_evidence": report.rejected,
                         "merged_away": before - report.suspected}
    return report


def apply_to_result(result: dict, report: FindingsReport) -> None:
    """Add the validated view to the run's result JSON (kept even where agent_findings does not exist)."""
    result["validation"] = report.validation
    result["coverage"] = report.coverage
    result["validated_findings"] = [r.to_dict() for r in report.records]


def summary_text(report: FindingsReport) -> str:
    n, m = report.suspected, report.rejected
    s = f"{n} suspected logic issue{'s' if n != 1 else ''}"
    return s + (f" ({m} rejected at validation)" if m else "")
