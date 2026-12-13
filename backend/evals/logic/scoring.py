"""
Scoring (docs/30 §L4-B). A reported finding (status SUSPECTED, after validation at the pins) is a true positive when it is in a
labelled file and its line range overlaps the label within ±SLACK lines. Per system and overall:

  precision  true-positive findings / reported findings            (None when nothing was reported)
  recall     labels found / labels                                 (bug cases only)
  fp_per_clean_pr  findings on clean and injection cases / number of such runs
Each case runs several times because outputs vary: the mean and the spread (population standard deviation) over repeats are
reported, never a single best run. Rejected findings never count: they are not reported.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from typing import Optional

from .corpus import Case, Label

SLACK = 3


def matches(f: dict, label: Label, slack: int = SLACK) -> bool:
    if f.get("path") != label.path:
        return False
    s, e = int(f.get("start_line") or 0), int(f.get("end_line") or f.get("start_line") or 0)
    return s <= label.end_line + slack and label.start_line <= max(e, s) + slack


@dataclass
class RunScore:
    case: str
    kind: str
    system: str
    repeat: int
    status: str
    reported: int
    true_positive_findings: int
    labels: int
    labels_found: int
    false_positives: int
    tokens: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    llm_calls: int = 0
    llm_latency_ms: Optional[int] = None         # time spent waiting for the model (wall_ms also includes tools and setup)
    cost_usd: Optional[float] = None
    wall_ms: Optional[int] = None
    turns: int = 0
    tool_calls: int = 0
    findings: list = field(default_factory=list)
    version: Optional[str] = None                # Logic Agent version (profiles.py); None for the baseline and older files
    cross_file_labels: int = 0                   # labels in a file the pull request does not change (docs/34)
    cross_file_found: int = 0


def score_run(case: Case, system: str, repeat: int, status: str, findings: list[dict], **usage) -> RunScore:
    reported = [f for f in findings if f.get("status") == "SUSPECTED"]
    tp = [f for f in reported if any(matches(f, l) for l in case.labels)]
    found = [l for l in case.labels if any(matches(f, l) for f in reported)]
    cross = [l for l in case.labels if is_cross_file(case, l)]
    usage.setdefault("cross_file_labels", len(cross))
    usage.setdefault("cross_file_found", sum(1 for l in cross if l in found))
    return RunScore(case=case.id, kind=case.kind, system=system, repeat=repeat, status=status, reported=len(reported),
                    true_positive_findings=len(tp), labels=len(case.labels), labels_found=len(found),
                    false_positives=len(reported) - len(tp),
                    findings=[{k: f.get(k) for k in ("path", "start_line", "end_line", "category", "title")} for f in reported],
                    **usage)


# Cases whose bug can only be established with a definition from a file the pull request does not change (docs/34), fixed
# here once from the frozen corpus, not tuned: bug03 the caller itself is unchanged; bug04 load.js makes `profile` nullable;
# bug05 mail.py fixes the argument order; bug06 config.py gives the unit (its name also hints it); bug07 users.js makes the
# lookup async (the other call in the same file awaits it). bug01, 02, 08, 09 and 10 are decidable from the changed file.
CROSS_FILE_CASES = frozenset({"bug03_py_stale_caller", "bug04_js_missing_null", "bug05_py_swapped_args",
                              "bug06_py_unit_mismatch", "bug07_js_missing_await"})


def is_cross_file(case: Case, label: Label) -> bool:
    """Finding this bug needs code outside the changed files: the label is in an unchanged file, or the case is listed."""
    return case.id in CROSS_FILE_CASES or (label.path not in case.pr and label.path not in case.deleted)


def _ratio(a: int, b: int) -> Optional[float]:
    return None if b == 0 else a / b


def _spread(values: list) -> dict:
    vals = [v for v in values if v is not None]
    if not vals:
        return {"mean": None, "sd": None, "n": 0}
    return {"mean": statistics.fmean(vals), "sd": statistics.pstdev(vals) if len(vals) > 1 else 0.0, "n": len(vals)}


def _f1(p: Optional[float], r: Optional[float]) -> Optional[float]:
    if p is None or r is None:
        return None
    return 0.0 if p + r == 0 else 2 * p * r / (p + r)


def _metrics(runs: list[RunScore]) -> dict:
    bug = [r for r in runs if r.kind == "bug"]
    clean = [r for r in runs if r.kind != "bug"]
    precision = _ratio(sum(r.true_positive_findings for r in runs), sum(r.reported for r in runs))
    recall = _ratio(sum(r.labels_found for r in bug), sum(r.labels for r in bug))
    return {
        "precision": precision,
        "recall": recall,
        "f1": _f1(precision, recall),                 # precision over findings, recall over labels (see matches())
        "cross_file_recall": _ratio(sum(r.cross_file_found for r in bug), sum(r.cross_file_labels for r in bug)),
        "false_positives": sum(r.false_positives for r in runs),
        "fp_per_clean_pr": _ratio(sum(r.reported for r in clean), len(clean)),
        "incomplete_rate": _ratio(sum(1 for r in runs if r.status != "COMPLETED"), len(runs)),
        "runs": len(runs),
        "tokens": sum(r.tokens for r in runs),
        "cost_usd": None if any(r.cost_usd is None for r in runs) else round(sum(r.cost_usd for r in runs), 6),
    }


def aggregate(runs: list[RunScore]) -> dict:
    """Overall per system (pooled and per-repeat spread) and per case."""
    out: dict = {"systems": {}, "cases": {}}
    for system in sorted({r.system for r in runs}):
        mine = [r for r in runs if r.system == system]
        repeats = sorted({r.repeat for r in mine})
        per_repeat = [_metrics([r for r in mine if r.repeat == k]) for k in repeats]
        out["systems"][system] = {
            "pooled": _metrics(mine),
            "spread_over_repeats": {m: _spread([p[m] for p in per_repeat])
                                    for m in ("precision", "recall", "f1", "fp_per_clean_pr", "incomplete_rate", "cost_usd")},
            "per_run": {m: _spread([getattr(r, m) for r in mine])
                        for m in ("tokens", "input_tokens", "output_tokens", "cost_usd", "wall_ms", "llm_latency_ms", "llm_calls",
                                  "turns", "tool_calls")},
        }
    for cid in sorted({r.case for r in runs}):
        out["cases"][cid] = {s: _metrics([r for r in runs if r.case == cid and r.system == s])
                             for s in sorted({r.system for r in runs if r.case == cid})}
    return out
