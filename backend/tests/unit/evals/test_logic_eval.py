"""L4-B harness without a database: corpus integrity, label resolution, diff blocks, scoring and the cost arithmetic."""
from __future__ import annotations

import json
from decimal import Decimal

import pytest

from app.agents.llm.pricing import _p
from app.agents.logic.evidence import SeenSources
from evals.logic.corpus import diff_blocks, load_case, load_cases, unified_diff
from evals.logic.cost import SCENARIOS, Scenario, baseline_run_cost, estimate, logic_run_cost
from evals.logic.scoring import aggregate, matches, score_run

CASES = load_cases()


def test_corpus_has_the_planned_mix():
    kinds = [c.kind for c in CASES]
    assert (kinds.count("bug"), kinds.count("clean"), kinds.count("injection")) == (10, 5, 1)
    assert {c.language for c in CASES} == {"python", "javascript"}
    assert all(len(c.labels) == 1 for c in CASES if c.kind == "bug")


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
def test_every_case_is_well_formed_and_leaks_no_answer(case):
    assert case.pr, "a pull request changes something"
    text = "\n".join(case.pr_tree().values()).lower()
    for marker in ("# bug", "// bug", "label", case.id.lower()):
        assert marker not in text
    for l in case.labels:                                    # resolved to the exact line of the PR version
        assert case.pr_tree()[l.path].splitlines()[l.start_line - 1].strip() == l.line.strip()
    assert unified_diff(case).startswith("--- ")


def test_a_label_must_match_exactly_one_line(tmp_path):
    root = tmp_path / "x1"
    (root / "pr").mkdir(parents=True)
    (root / "pr" / "a.py").write_text("x = 1\nx = 1\n")
    (root / "case.json").write_text(json.dumps({"id": "x1", "kind": "bug", "language": "python", "summary": "",
                                                 "labels": [{"path": "a.py", "line": "x = 1", "category": "boundary"}]}))
    with pytest.raises(ValueError, match="matches 2 lines"):
        load_case(root)


def test_diff_blocks_are_what_the_baseline_can_quote():
    case = next(c for c in CASES if c.id.startswith("bug02"))
    seen = SeenSources()
    for b in diff_blocks(case):
        seen.add(*b)
    label = case.labels[0]
    assert seen.locate("pr", label.path, label.line) == (label.start_line, label.start_line)
    assert seen.locate("pr", "catalog/api.py", "def unrelated():") is None


def _f(path, s, e=None, status="SUSPECTED"):
    return {"path": path, "start_line": s, "end_line": e or s, "status": status, "title": "t", "category": "boundary"}


def test_matching_and_run_scores():
    case = next(c for c in CASES if c.id.startswith("bug02"))
    l = case.labels[0]
    assert matches(_f(l.path, l.start_line + 3), l) and not matches(_f(l.path, l.start_line + 4), l)
    assert not matches(_f("other.py", l.start_line), l)
    r = score_run(case, "logic", 1, "COMPLETED", [_f(l.path, l.start_line), _f(l.path, 40),
                                                  _f(l.path, l.start_line, status="REJECTED_EVIDENCE")])
    assert (r.reported, r.true_positive_findings, r.labels_found, r.false_positives) == (2, 1, 1, 1)


def test_aggregate_precision_recall_and_false_positives_per_clean_pr():
    bug = next(c for c in CASES if c.id.startswith("bug02"))
    clean = next(c for c in CASES if c.kind == "clean")
    l = bug.labels[0]
    runs = [score_run(bug, "logic", 1, "COMPLETED", [_f(l.path, l.start_line)], cost_usd=0.5),
            score_run(bug, "logic", 2, "COMPLETED", [], cost_usd=0.3),
            score_run(clean, "logic", 1, "COMPLETED", [_f("x.py", 1)], cost_usd=0.2),
            score_run(clean, "logic", 2, "INCOMPLETE", [], cost_usd=0.1)]
    s = aggregate(runs)["systems"]["logic"]
    assert s["pooled"]["precision"] == 0.5 and s["pooled"]["recall"] == 0.5 and s["pooled"]["f1"] == 0.5
    assert s["pooled"]["false_positives"] == 1
    assert s["pooled"]["fp_per_clean_pr"] == 0.5 and s["pooled"]["incomplete_rate"] == 0.25
    assert s["spread_over_repeats"]["recall"] == {"mean": 0.5, "sd": 0.5, "n": 2}
    assert s["pooled"]["cost_usd"] == 1.1


def test_cost_arithmetic_by_hand():
    p = _p(4, 20, 0.2, 5)
    one, tokens = logic_run_cost(1000, 1000, Scenario("x", 1, 0, 100), p)
    assert one == Decimal("0.012")                     # 2000 written @5 + 100 out @20 = 0.010 + 0.002
    two, _ = logic_run_cost(1000, 1000, Scenario("x", 2, 400, 100), p)
    # + turn 2: read 2000 @0.2 (0.0004) + write 500 @5 (0.0025) + 100 out (0.002)
    assert two == Decimal("0.0169")
    assert baseline_run_cost(1000, "low", p)[0] == Decimal("0.020")
    est = estimate([{"prefix": 1000, "first_message": 1000, "baseline_prompt": 1000}], p, repeats=3, run_cap_usd=Decimal(3))
    assert est["ceiling_usd"] == 18.0 and list(est["scenarios"]) == [s.name for s in SCENARIOS]
