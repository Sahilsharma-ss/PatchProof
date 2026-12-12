"""
Deduplication of validated findings (docs/30 §L3): same path, same category and line ranges that overlap within ±MERGE_SLACK
lines are one finding. The merged finding keeps the union of the evidence, the highest severity, the highest confidence, the
title of the strongest member, every member's title (`merged_titles`) and their ids (`merged_from`).

Only SUSPECTED findings are merged. A rejected finding is a record of what the model claimed and why it failed; merging it into
a valid one would hide that, so rejected findings are left as they are.
"""
from __future__ import annotations

from .records import CONFIDENCE_RANK, SEVERITY_RANK, SUSPECTED, FindingRecord

MERGE_SLACK = 2


def _overlaps(a: FindingRecord, b: FindingRecord) -> bool:
    return a.start_line <= b.end_line + MERGE_SLACK and b.start_line <= a.end_line + MERGE_SLACK


def _strength(f: FindingRecord) -> tuple:
    return (SEVERITY_RANK.get(f.severity, 0), CONFIDENCE_RANK.get(f.confidence, 0))


def _merge(group: list[FindingRecord]) -> FindingRecord:
    group = sorted(group, key=_strength, reverse=True)
    head = group[0]
    if len(group) == 1:
        return head
    evidence, keys = [], set()
    for f in group:
        for e in f.evidence:
            if e.key() not in keys:
                keys.add(e.key())
                evidence.append(e)
    affected, ids = [], set()
    for f in group:
        for s in f.affected_symbols:
            if s["symbol_id"] not in ids:
                ids.add(s["symbol_id"])
                affected.append(s)
    head.evidence = evidence
    head.affected_symbols = affected
    head.start_line = min(f.start_line for f in group)
    head.end_line = max(f.end_line for f in group)
    head.severity = max((f.severity for f in group), key=lambda s: SEVERITY_RANK.get(s, 0))
    head.confidence = max((f.confidence for f in group), key=lambda c: CONFIDENCE_RANK.get(c, 0))
    head.merged_from = [f.local_id for f in sorted(group, key=lambda f: f.local_id)]
    head.merged_titles = [f.title for f in group]
    head.local_id = "+".join(head.merged_from)
    return head


def dedupe(records: list[FindingRecord]) -> list[FindingRecord]:
    """-> SUSPECTED findings merged (stable order of first appearance), then the rejected ones unchanged."""
    valid = [f for f in records if f.status == SUSPECTED]
    rest = [f for f in records if f.status != SUSPECTED]
    order = {id(f): i for i, f in enumerate(valid)}
    groups: list[list[FindingRecord]] = []
    by_key: dict[str, list[list[FindingRecord]]] = {}
    for f in sorted(valid, key=lambda f: (f.dedup_key, f.start_line, f.end_line)):
        bucket = by_key.setdefault(f.dedup_key, [])
        # sorted by start line, so a finding can only join the most recent group of its key (transitive chains included)
        if bucket and any(_overlaps(f, g) for g in bucket[-1]):
            bucket[-1].append(f)
        else:
            bucket.append([f])
            groups.append(bucket[-1])
    groups.sort(key=lambda g: min(order[id(x)] for x in g))
    merged = [_merge(g) for g in groups]
    return merged + rest
