"""Agreement between two independent labellers (design doc 08, section 14.3)."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from ..harness.labels import Label


def cohen_kappa(a: list[str], b: list[str]) -> float | None:
    """Cohen's kappa for two lists of categorical ratings of the same items."""
    n = len(a)
    if n == 0 or len(b) != n:
        return None
    observed = sum(x == y for x, y in zip(a, b)) / n
    ca, cb = Counter(a), Counter(b)
    expected = sum((ca[k] / n) * (cb[k] / n) for k in set(ca) | set(cb))
    return None if expected == 1 else (observed - expected) / (1 - expected)


def same_answer(x: Label, y: Label) -> bool:
    """Same verdict AND the same substance: internal -> same target; external -> same origin; ambiguous -> same set; unresolvable -> same reason."""
    if x.verdict != y.verdict:
        return False
    if x.verdict == "internal":
        return x.targets[0].matches(y.targets[0]) and y.targets[0].matches(x.targets[0])
    if x.verdict == "external":
        return x.origin == y.origin
    if x.verdict == "ambiguous":
        return all(any(t.matches(u) for u in y.targets) for t in x.targets) and len(x.targets) == len(y.targets)
    return x.reason == y.reason


@dataclass
class Agreement:
    n: int
    verdict_agreement: float
    kappa_verdict: float | None
    full_agreement: float
    disagreements: list[str]          # site ids needing adjudication


def compare(a: dict[str, Label], b: dict[str, Label]) -> Agreement:
    keys = sorted(set(a) & set(b))
    va, vb = [a[k].verdict for k in keys], [b[k].verdict for k in keys]
    dis = [k for k in keys if not same_answer(a[k], b[k])]
    n = len(keys)
    return Agreement(n, sum(x == y for x, y in zip(va, vb)) / n if n else 0.0, cohen_kappa(va, vb),
                     (n - len(dis)) / n if n else 0.0, dis)
