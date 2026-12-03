"""
Regression gate for the Python resolver on the Tier A corpus (imports: R2; name-based calls: R3).

This is NOT an accuracy claim. The fixtures and labels were written by the same author as the resolver (labels
first, committed before any resolver code, but still one mind), the corpus is small, and a perfect score on 31
import labels says little about other repositories. It guards against regressions and documents the contract;
the accuracy statement needs the independent labels and the held-out Tier B sample (design doc 08, section 14).
"""
from __future__ import annotations

from .harness.resolver_predictor import resolver_predictor
from .harness.metrics import score
from .run import collect


def test_import_gate_tier_a():
    pairs, problems, missing = collect(resolver_predictor)
    assert problems == [] and missing == []
    m = score([(l, p) for l, p in pairs if l.ref_kind == "import"])
    assert m.n >= 30                                          # the import labels were actually scored
    assert m.fp_overlink == 0 and m.fp_wrong == 0            # never a relationship that should not exist
    assert m.precision == 1.0 and m.recall >= 0.95
    assert m.ext_tp == m.ext_tp + m.ext_fn and m.ext_origin_ok == m.ext_tp      # every external found, origin right
    assert m.amb_labelled == m.amb_equal                                          # ambiguity sets are exact
    assert m.linked_by_status["EXACT"][0] == m.linked_by_status["EXACT"][1]       # EXACT is never wrong


# Constructs the planned phases handle (classes R4, typed receivers R5). Until then they must come out UNRESOLVED,
# never as a guess; when a phase lands its tags leave this set and the gate below tightens by itself.
DEFERRED_TAGS = {"self_method", "cls_constructor", "super", "inherited_method", "static_method", "class_method", "c3_mro",
                 "local_instance", "annotation", "annotation_chain", "instance_attribute", "reassigned", "flow_sensitive",
                 "return_annotation", "union_type"}


def deferred(label) -> bool:
    return bool(label.tags & DEFERRED_TAGS) or label.reason == "external_base"


def correct(label, p) -> bool:
    if label.verdict == "internal":
        return p.status in ("EXACT", "INFERRED") and label.targets[0].matches(p.target)
    if label.verdict == "external":
        return p.status == "EXTERNAL" and p.origin == label.origin
    if label.verdict == "ambiguous":
        return p.status == "AMBIGUOUS" and len(p.candidates) == len(label.targets) and all(
            any(t.matches(c) for c in p.candidates) for t in label.targets)
    return p.status == "UNRESOLVED" and p.reason == label.reason


def test_call_gate_tier_a():
    pairs, problems, missing = collect(resolver_predictor)
    assert problems == [] and missing == []
    calls = [(l, p) for l, p in pairs if l.ref_kind == "call"]
    assert len(calls) >= 110
    m = score(calls)
    assert m.not_predicted == 0
    # the principle: never a relationship that should not exist, never a wrong target, EXACT never wrong
    assert m.fp_overlink == 0 and m.fp_wrong == 0 and m.precision == 1.0
    assert m.linked_by_status["EXACT"][0] == m.linked_by_status["EXACT"][1]

    in_scope = [(l, p) for l, p in calls if not deferred(l)]
    assert len(in_scope) >= 85
    missed = [(l.path, l.line, l.key) for l, p in in_scope if not correct(l, p)]
    assert missed == []                                    # every label of this phase's scope is right, reason included
    s = score(in_scope)
    assert s.recall == 1.0 and s.ext_tp == s.ext_tp + s.ext_fn and s.amb_labelled == s.amb_equal


def test_every_remaining_miss_is_a_known_deferred_construct_and_unresolved():
    """The ledger of what R4/R5 still owe: nothing outside it may be wrong, and nothing in it may be linked wrongly."""
    pairs, _, _ = collect(resolver_predictor)
    for l, p in pairs:
        if l.ref_kind != "call" or correct(l, p):
            continue
        assert deferred(l), (l.path, l.line, l.key)
        assert p.status == "UNRESOLVED", (l.path, l.line, l.key, p.status)        # prefer unresolved over a guess
