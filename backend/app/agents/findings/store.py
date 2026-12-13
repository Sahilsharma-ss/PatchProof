"""
Persistence of validated findings (agent_findings, migration 0017). The only writer of that table.

Each run's findings are written in one transaction on the review store's own session, never inside a retrieval transaction.
`findings_available()` lets the service run against a database where 0017 is not applied (the findings then stay in the run's
`result` JSON only, which the API also reads).
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from .records import FindingRecord


def findings_available(db: Session) -> bool:
    return bool(db.execute(text("SELECT to_regclass('public.agent_findings') IS NOT NULL")).scalar())


def record_findings(store, *, run_id, review_id, repo_id, pr_number: int, head_sha: Optional[str], agent: str,
                    records: list[FindingRecord]) -> int:
    """Insert the run's findings (seq in the given order). -> rows written; 0 when the table does not exist."""
    from database.models import AgentFinding
    if not records:
        return 0

    def go(db: Session) -> int:
        if not findings_available(db):
            return 0
        db.add_all([AgentFinding(
            run_id=run_id, review_id=review_id, repo_id=repo_id, pr_number=pr_number, head_sha=head_sha, agent=agent, seq=i,
            local_id=f.local_id[:64], status=f.status, category=f.category[:40], severity=f.severity[:16],
            confidence=f.confidence[:16], pr_relation=(f.pr_relation or None) and f.pr_relation[:16], title=f.title,
            explanation=f.explanation, trigger_example=f.trigger, symbol=f.symbol, path=f.path, start_line=f.start_line,
            end_line=f.end_line, version=f.version, evidence=[e for e in f.to_dict()["evidence"]],
            affected_symbols=f.affected_symbols, rejection_reasons=f.rejection_reasons, dedup_key=f.dedup_key,
            merged_from=f.merged_from, merged_titles=f.merged_titles) for i, f in enumerate(records, 1)])
        return len(records)
    publish = getattr(store, "publish", None) or store.write          # fenced for a review job (docs/33)
    return publish(go)
