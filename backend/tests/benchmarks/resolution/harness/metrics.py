"""
Scoring of predictions against hand labels (definitions: docs/08_Reference_Resolution_Design.md section 14.5).

A prediction is a `Prediction`; a site a predictor does not handle is skipped (counted `not_predicted`).
  TP           linked (EXACT/INFERRED), label internal, same target
  FP_wrong     linked, label internal, different target
  FP_overlink  linked, label external / ambiguous / unresolvable  (a relationship that should not exist)
  FN           label internal and the prediction is not a link to the right target (a wrong link is FP_wrong AND FN)
  TN           label not internal and no link
"""
from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from .labels import Label, Target

LINKED = ("EXACT", "INFERRED")
STATUSES = ("EXACT", "INFERRED", "AMBIGUOUS", "EXTERNAL", "UNRESOLVED", "PENDING")


@dataclass(frozen=True)
class Prediction:
    status: str
    target: Target | None = None
    candidates: tuple[Target, ...] = ()
    reason: str | None = None
    origin: str | None = None

    def __post_init__(self):
        if self.status not in STATUSES:
            raise ValueError(f"unknown status {self.status!r}")
        if (self.status in LINKED) != (self.target is not None):
            raise ValueError("a target is present exactly when the status is EXACT or INFERRED")


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float] | None:
    """95% Wilson score interval for k successes in n trials."""
    if n == 0:
        return None
    p = k / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, centre - half), min(1.0, centre + half)


def _ratio(num: int, den: int) -> float | None:
    return num / den if den else None


@dataclass
class Metrics:
    n: int = 0
    tp: int = 0
    fp_wrong: int = 0
    fp_overlink: int = 0
    fn: int = 0
    tn: int = 0
    not_predicted: int = 0
    missing_raw_internal: int = 0               # internal labels whose raw reference the extractor never produced
    status_counts: Counter = field(default_factory=Counter)
    linked_by_status: dict = field(default_factory=lambda: defaultdict(lambda: [0, 0]))   # status -> [correct, total]
    reasons: Counter = field(default_factory=Counter)
    ext_tp: int = 0
    ext_fn: int = 0
    ext_origin_ok: int = 0
    amb_labelled: int = 0
    amb_equal: int = 0
    amb_contains: int = 0

    @property
    def precision(self): return _ratio(self.tp, self.tp + self.fp_wrong + self.fp_overlink)
    @property
    def recall(self): return _ratio(self.tp, self.tp + self.fn)
    @property
    def f1(self):
        p, r = self.precision, self.recall
        return None if p is None or r is None or p + r == 0 else 2 * p * r / (p + r)
    @property
    def coverage(self):
        """(EXACT + INFERRED + EXTERNAL) / predicted references: how many got a definite classification."""
        c = self.status_counts
        return _ratio(c["EXACT"] + c["INFERRED"] + c["EXTERNAL"], self.n)
    @property
    def ambiguity_rate(self): return _ratio(self.status_counts["AMBIGUOUS"], self.n)
    @property
    def unresolved_rate(self): return _ratio(self.status_counts["UNRESOLVED"] + self.status_counts["PENDING"], self.n)

    def interval(self, name: str):
        if name == "precision":
            return wilson(self.tp, self.tp + self.fp_wrong + self.fp_overlink)
        if name == "recall":
            return wilson(self.tp, self.tp + self.fn)
        raise KeyError(name)


def _same_set(label_targets, cands) -> bool:
    return len(label_targets) == len(cands) and all(any(t.matches(c) for c in cands) for t in label_targets)


def _contains_set(label_targets, cands) -> bool:
    return all(any(t.matches(c) for c in cands) for t in label_targets)


def score(pairs: list[tuple[Label, Prediction | None]]) -> Metrics:
    m = Metrics()
    for label, pred in pairs:
        if pred is None:
            m.not_predicted += 1
            continue
        m.n += 1
        m.status_counts[pred.status] += 1
        linked = pred.status in LINKED
        if pred.reason and pred.status in ("UNRESOLVED", "AMBIGUOUS"):
            m.reasons[pred.reason] += 1
        if label.verdict == "internal":
            correct = linked and label.targets[0].matches(pred.target)
            if correct:
                m.tp += 1
            else:
                m.fn += 1
                if linked:
                    m.fp_wrong += 1
        else:
            if linked:
                m.fp_overlink += 1
            else:
                m.tn += 1
        if linked:
            ok = label.verdict == "internal" and label.targets[0].matches(pred.target)
            m.linked_by_status[pred.status][1] += 1
            m.linked_by_status[pred.status][0] += int(ok)
        if label.verdict == "external":
            if pred.status == "EXTERNAL":
                m.ext_tp += 1
                m.ext_origin_ok += int(pred.origin == label.origin)
            else:
                m.ext_fn += 1
        if label.verdict == "ambiguous":
            m.amb_labelled += 1
            if pred.status == "AMBIGUOUS":
                m.amb_equal += int(_same_set(label.targets, pred.candidates))
                m.amb_contains += int(_contains_set(label.targets, pred.candidates))
    return m


def breakdown(pairs, key) -> dict[str, Metrics]:
    """Metrics per group, `key(label)` returning an iterable of group names (e.g. its tags)."""
    groups: dict[str, list] = defaultdict(list)
    for label, pred in pairs:
        for g in key(label):
            groups[g].append((label, pred))
    return {g: score(v) for g, v in sorted(groups.items())}
