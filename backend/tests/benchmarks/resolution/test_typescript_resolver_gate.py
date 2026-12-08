"""
Regression gate for the TypeScript resolver on the Tier A corpus (fixtures/typescript, labels `//=>`).

NOT an accuracy claim: the fixtures, labels and resolver share one author, the corpus is small and was written to
cover each hazard once. It guards against regressions and documents the contract. The accuracy statement needs the
independent held-out sample (docs/12_TypeScript_Resolution_Design.md and the Tier B report).
"""
from __future__ import annotations

from .harness.baseline import name_only
from .harness.languages import TYPESCRIPT
from .harness.metrics import score
from .harness.resolver_predictor import resolver_predictor
from .run import collect
from .test_python_resolver_gate import correct

# Constructs the resolver deliberately does not follow, labelled with what is true anyway. They must come out
# UNRESOLVED, never as a guess.
DEFERRED_TAGS = {
    "needs_block_scopes",          # the extractor gives no block ranges: a name declared in an inner block AND outside
    "mutable_binding",             # `let x = new C()`: later assignments are not visible
    "external_receiver_type",      # methods of instances of builtin / external classes (`new Map().get`, `"a".toUpperCase`)
    "call_apply",                  # `f.call(...)`, `f.apply(...)`
    "object_literal",              # methods of object literals (`obj.method()`)
    "type_alias",                  # `type Maybe = Repo | null`: the alias's target is not in the stored facts
    "getter_type",                 # `this.repo.save()` where `repo` is a getter with a return annotation
    "generic_bound",               # `<T extends Repo>(x: T)`: the bound is not followed
}


def deferred(label) -> bool:
    return bool(label.tags & DEFERRED_TAGS)


def run(predictor=resolver_predictor):
    return collect(predictor, None, TYPESCRIPT)


def test_the_corpus_is_consistent_with_the_extractor():
    _, problems, missing = run()
    assert problems == [] and missing == []


def test_import_gate_tier_a():
    pairs, _, _ = run()
    imports = [(l, p) for l, p in pairs if l.ref_kind == "import"]
    assert len(imports) >= 100
    m = score(imports)
    assert m.not_predicted == 0
    assert m.fp_overlink == 0 and m.fp_wrong == 0 and m.precision == 1.0 and m.recall == 1.0
    assert [(l.path, l.line, l.key) for l, p in imports if not correct(l, p)] == []
    assert m.ext_tp == m.ext_tp + m.ext_fn and m.ext_origin_ok == m.ext_tp
    assert m.amb_labelled == m.amb_equal
    assert m.linked_by_status["EXACT"][0] == m.linked_by_status["EXACT"][1]


def test_call_gate_tier_a():
    pairs, _, _ = run()
    calls = [(l, p) for l, p in pairs if l.ref_kind == "call"]
    assert len(calls) >= 210
    m = score(calls)
    assert m.not_predicted == 0
    # the principle: never a relationship that should not exist, never a wrong target, EXACT/INFERRED never wrong
    assert m.fp_overlink == 0 and m.fp_wrong == 0 and m.precision == 1.0
    for status in ("EXACT", "INFERRED"):
        assert m.linked_by_status[status][0] == m.linked_by_status[status][1]
    in_scope = [(l, p) for l, p in calls if not deferred(l)]
    assert len(in_scope) >= 195
    assert [(l.path, l.line, l.key) for l, p in in_scope if not correct(l, p)] == []    # reasons included
    s = score(in_scope)
    assert s.recall == 1.0 and s.ext_tp == s.ext_tp + s.ext_fn and s.amb_labelled == s.amb_equal


def test_every_remaining_miss_is_a_known_deferred_construct_and_unresolved():
    """The ledger of what this version leaves out: nothing outside it may be wrong, nothing in it may be linked."""
    pairs, _, _ = run()
    for l, p in pairs:
        if correct(l, p):
            continue
        assert deferred(l), (l.path, l.line, l.key)
        assert p.status == "UNRESOLVED", (l.path, l.line, l.key, p.status)          # prefer unresolved over a guess


def test_base_class_gate_tier_a():
    pairs, _, _ = run()
    bases = [(l, p) for l, p in pairs if l.ref_kind == "base"]
    assert len(bases) >= 18
    assert [(l.path, l.line, l.key) for l, p in bases if not correct(l, p)] == []
    m = score(bases)
    assert m.fp_wrong == 0 and m.fp_overlink == 0 and m.recall == 1.0
    assert {l.verdict for l, _ in bases} == {"internal", "external", "unresolvable"}
    assert any(l.key in ("IStore", "A", "B") for l, _ in bases)                       # interfaces (implements / extends) are covered


def test_the_corpus_covers_every_verdict_and_every_status_of_a_result():
    pairs, _, _ = run()
    assert {l.verdict for l, _ in pairs} == {"internal", "external", "ambiguous", "unresolvable"}
    assert {p.status for _, p in pairs} == {"EXACT", "INFERRED", "AMBIGUOUS", "EXTERNAL", "UNRESOLVED"}
    assert {"asset_module", "alias_unsupported", "member_not_found", "import_unresolved", "rebound", "untyped_receiver",
            "callable_value", "name_not_found", "partial_file", "external_base", "unsupported_construct",
            "mro_incomplete", "module_not_found"} <= {l.reason for l, _ in pairs if l.reason}


def test_the_resolver_beats_the_name_only_baseline_on_the_same_labels():
    """The baseline links by name (and cannot do imports); the resolver must be both more precise and more complete."""
    base_pairs, _, _ = run(name_only)
    res_pairs, _, _ = run()
    calls = lambda ps: [(l, p) for l, p in ps if l.ref_kind == "call" and not deferred(l)]    # noqa: E731
    b, r = score(calls(base_pairs)), score(calls(res_pairs))
    assert r.precision > b.precision and r.recall > b.recall
    assert b.fp_overlink + b.fp_wrong > 0                     # the baseline really does link by name where it must not
