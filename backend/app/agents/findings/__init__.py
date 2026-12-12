"""L3: findings validated at the pins, deduplicated and stored, with mechanical coverage (docs/30 §L3)."""
from .coverage import compute_coverage
from .dedupe import MERGE_SLACK, dedupe
from .process import FindingsReport, apply_to_result, has_findings, process_findings, summary_text
from .records import REJECTED_EVIDENCE, STATUSES, SUSPECTED, VERIFIED, EvidenceCheck, FindingRecord
from .store import findings_available, record_findings
from .validate import validate_findings

__all__ = ["compute_coverage", "MERGE_SLACK", "dedupe", "FindingsReport", "apply_to_result", "has_findings", "process_findings",
           "summary_text", "REJECTED_EVIDENCE", "STATUSES", "SUSPECTED", "VERIFIED", "EvidenceCheck", "FindingRecord",
           "findings_available", "record_findings", "validate_findings"]
