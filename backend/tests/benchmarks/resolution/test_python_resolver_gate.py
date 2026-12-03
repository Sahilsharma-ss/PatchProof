"""
Regression gate for the Python resolver on the Tier A corpus.

This is NOT an accuracy claim. The fixtures and labels were written by the same author as the resolver (labels
first, committed before any resolver code, but still one mind), the corpus is small, and a perfect score on 31
import labels says little about other repositories. It guards against regressions and documents the contract;
the accuracy statement needs the independent labels and the held-out Tier B sample (design doc 08, section 14).
"""
from __future__ import annotations

from .harness.python_resolver import python_resolver
from .harness.metrics import score
from .run import collect


def test_import_gate_tier_a():
    pairs, problems, missing = collect(python_resolver)
    assert problems == [] and missing == []
    m = score([(l, p) for l, p in pairs if l.ref_kind == "import"])
    assert m.n >= 30                                          # the import labels were actually scored
    assert m.fp_overlink == 0 and m.fp_wrong == 0            # never a relationship that should not exist
    assert m.precision == 1.0 and m.recall >= 0.95
    assert m.ext_tp == m.ext_tp + m.ext_fn and m.ext_origin_ok == m.ext_tp      # every external found, origin right
    assert m.amb_labelled == m.amb_equal                                          # ambiguity sets are exact
    assert m.linked_by_status["EXACT"][0] == m.linked_by_status["EXACT"][1]       # EXACT is never wrong


def test_calls_are_not_predicted_yet():
    pairs, _, _ = collect(python_resolver)
    assert all(p is None for l, p in pairs if l.ref_kind == "call")
