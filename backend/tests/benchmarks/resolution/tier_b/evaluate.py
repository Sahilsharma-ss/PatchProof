"""Scoring a resolver against final labels of a real repository, and describing it without labels."""
from __future__ import annotations

import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from ..harness.baseline import name_only
from ..harness.labels import Label
from ..harness.metrics import LINKED, Metrics, Prediction, score, wilson
from ..harness.raw import FixtureFacts
from ..harness.resolver_predictor import resolver_predictor
from .sampling import site_key, split_of


@dataclass
class Row:
    key: str
    label: Label
    prediction: Prediction | None
    call_kind: str | None


@dataclass
class Evaluation:
    package: str
    split: str
    rows: list[Row] = field(default_factory=list)

    def pairs(self, pred=lambda r: True):
        return [(r.label, r.prediction) for r in self.rows if pred(r)]


def evaluate(facts: FixtureFacts, labels: dict[str, Label], predictor, *, seed: int, split: str | None) -> Evaluation:
    sites = {site_key(s): s for s in facts.sites}
    ev = Evaluation(facts.name, split or "all")
    for key, label in sorted(labels.items()):
        if split is not None and split_of(key, seed) != split:
            continue
        site = sites[key]
        ev.rows.append(Row(key, label, predictor(facts, site), site.call_kind))
    return ev


def correct(label: Label, p: Prediction) -> bool:
    if label.verdict == "internal":
        return p.status in LINKED and label.targets[0].matches(p.target)
    if label.verdict == "external":
        return p.status == "EXTERNAL" and p.origin == label.origin
    if label.verdict == "ambiguous":
        return p.status == "AMBIGUOUS" and len(p.candidates) == len(label.targets) and all(
            any(t.matches(c) for c in p.candidates) for t in label.targets)
    return p.status == "UNRESOLVED" and p.reason == label.reason


def verdict_correct_ignoring_reason(label: Label, p: Prediction) -> bool:
    """For `unresolvable` labels: right to withhold, even if the reason code differs."""
    return label.verdict == "unresolvable" and p.status == "UNRESOLVED"


def describe_prediction(p: Prediction) -> str:
    if p.status in LINKED:
        return f"{p.status} {p.target.path}::{p.target.qualname}"
    if p.status == "AMBIGUOUS":
        return "AMBIGUOUS " + ",".join(f"{t.path}::{t.qualname}" for t in p.candidates)
    if p.status == "EXTERNAL":
        return f"EXTERNAL {p.origin}"
    return f"UNRESOLVED {p.reason}"


def describe_label(l: Label) -> str:
    if l.verdict == "internal":
        return f"internal {l.targets[0].path}::{l.targets[0].qualname} ({l.tier})"
    if l.verdict == "external":
        return f"external {l.origin}"
    if l.verdict == "ambiguous":
        return "ambiguous " + ",".join(f"{t.path}::{t.qualname}" for t in l.targets)
    return f"unresolvable {l.reason}"


def _ci(k: int, n: int) -> str:
    c = wilson(k, n)
    return "n/a" if c is None else f"{100 * k / n:.1f}% [{100 * c[0]:.1f}, {100 * c[1]:.1f}]"


def metrics_table(title_rows: list[tuple[str, Metrics]]) -> str:
    out = ["| group | n | precision [95% CI] | recall [95% CI] | TP | wrong | over-link | FN | withheld correctly |",
           "|---|---|---|---|---|---|---|---|---|"]
    for name, m in title_rows:
        out.append(f"| {name} | {m.n} | {_ci(m.tp, m.tp + m.fp_wrong + m.fp_overlink)} | {_ci(m.tp, m.tp + m.fn)} | "
                   f"{m.tp} | {m.fp_wrong} | {m.fp_overlink} | {m.fn} | {m.tn} |")
    return "\n".join(out)


def calibration(m: Metrics) -> str:
    rows = []
    for status in ("EXACT", "INFERRED"):
        ok, tot = m.linked_by_status.get(status, [0, 0])
        rows.append(f"{status}: {_ci(ok, tot)} correct of {tot} linked")
    return "; ".join(rows)


def errors(ev: Evaluation) -> list[str]:
    out = []
    for r in ev.rows:
        if r.prediction is None:
            out.append(f"{r.key}: no prediction")
        elif not correct(r.label, r.prediction):
            note = "" if not verdict_correct_ignoring_reason(r.label, r.prediction) else "  (withheld correctly, different reason)"
            out.append(f"{r.key}\n    label:     {describe_label(r.label)}\n    resolver:  {describe_prediction(r.prediction)}{note}")
    return out


def report(ev: Evaluation) -> dict:
    """All headline figures for one evaluation as plain data."""
    by_kind: dict[str, list] = defaultdict(list)
    by_call: dict[str, list] = defaultdict(list)
    for r in ev.rows:
        by_kind[r.label.ref_kind].append((r.label, r.prediction))
        if r.label.ref_kind == "call":
            by_call[r.call_kind or "OTHER"].append((r.label, r.prediction))
    allm = score(ev.pairs())
    return {"all": allm, "by_kind": {k: score(v) for k, v in sorted(by_kind.items())},
            "by_call_kind": {k: score(v) for k, v in sorted(by_call.items())},
            "label_mix": Counter(r.label.verdict for r in ev.rows),
            "wrong_reason_but_withheld": sum(1 for r in ev.rows if r.prediction and not correct(r.label, r.prediction)
                                             and verdict_correct_ignoring_reason(r.label, r.prediction))}


def describe(facts: FixtureFacts) -> dict:
    """Resolver output distribution over EVERY reference of a repository (no labels needed) and the time it took."""
    from app.resolution.registry import resolvers_for
    cls = resolvers_for(facts.language.file_languages)[0]
    t = time.perf_counter()
    resolver = cls(facts.view)
    imports = resolver.resolve_imports()
    calls = resolver.resolve_calls()
    hierarchy = resolver.resolve_hierarchy()
    seconds = time.perf_counter() - t
    def dist(results):
        status = Counter(r.status for r in results)
        reasons = Counter(r.reason for r in results if r.reason)
        return {"total": len(results), "status": dict(status), "reasons": dict(reasons.most_common(12))}
    return {"files": len(facts.files), "files_partial_or_failed": sum(1 for s in facts.files.values() if s != "PARSED"),
            "symbols": len(facts.symbols), "seconds": round(seconds, 2),
            "calls": dist(list(calls.values())), "imports": dist(list(imports.values())),
            "bases": dist([b.resolution for b in hierarchy.bases]), "override_edges": len(hierarchy.overrides),
            "name_only_unique": None}
