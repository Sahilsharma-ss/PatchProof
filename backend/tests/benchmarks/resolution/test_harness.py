"""Tests of the benchmark harness itself (scorer, label parser, validator) and of the committed fixtures."""
from __future__ import annotations

from pathlib import Path

import pytest

from .harness.baseline import name_only
from .harness.labels import Label, LabelError, Target, parse_fixture_labels, _parse_entry
from .harness.languages import LANGUAGES
from .harness.metrics import Prediction, breakdown, score, wilson
from .harness.raw import load_facts
from .harness.validate import validate
from .run import collect, fixture_dirs

PYTHON = LANGUAGES["python"]
FIXTURE_DIRS = fixture_dirs(PYTHON)


def lab(verdict, **kw) -> Label:
    base = dict(fixture="f", path="a.py", line=1, ref_kind="call", key="x", index=0, verdict=verdict)
    base.update(kw)
    return Label(**base)


T = lambda q, line=None: Target("a.py", q, line)   # noqa: E731


# ---------------------------------------------------------------- label parsing

def parse(entry):
    return _parse_entry("f", "a.py", 1, entry, {})


def test_parse_internal_with_tags_and_line():
    l = parse("f | internal a.py::Cls.m@12 inferred | tags=x,y")
    assert l.verdict == "internal" and l.tier == "inferred" and l.tags == {"x", "y"}
    assert l.targets == (Target("a.py", "Cls.m", 12),)


def test_parse_import_subject_and_other_verdicts():
    assert parse("import .a:fa | internal top/a.py::fa exact").ref_kind == "import"
    assert parse("np.zeros | external third_party numpy.zeros").ext_path == "numpy.zeros"
    assert len(parse("f | ambiguous a.py::f, b.py::f").targets) == 2
    assert parse("f | unresolvable dynamic_callee").reason == "dynamic_callee"
    assert parse("t | internal a.py::t exact | gap=E1").gap == "E1"


@pytest.mark.parametrize("bad", [
    "f", "f | maybe a.py::f", "f | internal a.py::f", "f | internal a.py::f certain",
    "f | external mars", "f | ambiguous a.py::f", "f | unresolvable", "f | unresolvable a b",
    "f | internal a.py::f exact | colour=red",
])
def test_bad_labels_are_rejected(bad):
    with pytest.raises(LabelError):
        parse(bad)


def test_duplicate_sites_get_increasing_index():
    seen: dict = {}
    a = _parse_entry("f", "a.py", 3, "g | unresolvable x", seen)
    b = _parse_entry("f", "a.py", 3, "g | unresolvable x", seen)
    assert (a.index, b.index) == (0, 1)


def test_target_line_is_compared_only_when_the_label_names_one():
    assert Target("a.py", "f").matches(Target("a.py", "f", 7))
    assert Target("a.py", "f", 4).matches(Target("a.py", "f", 4))
    assert not Target("a.py", "f", 4).matches(Target("a.py", "f", 7))
    assert not Target("a.py", "f").matches(Target("a.py", "g"))
    assert not Target("a.py", "f").matches(None)


# ---------------------------------------------------------------- scoring

def test_each_outcome_is_counted_once():
    pairs = [
        (lab("internal", targets=(T("f"),), tier="exact"), Prediction("EXACT", target=T("f"))),         # TP
        (lab("internal", targets=(T("f"),), tier="exact"), Prediction("INFERRED", target=T("g"))),      # FP_wrong + FN
        (lab("internal", targets=(T("f"),), tier="exact"), Prediction("AMBIGUOUS", candidates=(T("f"), T("g")))),  # FN
        (lab("external", origin="stdlib"), Prediction("EXACT", target=T("f"))),                         # FP_overlink
        (lab("unresolvable", reason="r"), Prediction("UNRESOLVED", reason="r")),                         # TN
        (lab("ambiguous", targets=(T("f"), T("g"))), Prediction("EXACT", target=T("f"))),               # FP_overlink
    ]
    m = score(pairs)
    assert (m.tp, m.fp_wrong, m.fp_overlink, m.fn, m.tn) == (1, 1, 2, 2, 1)
    assert m.precision == pytest.approx(1 / 4) and m.recall == pytest.approx(1 / 3)
    assert m.linked_by_status["EXACT"] == [1, 3] and m.linked_by_status["INFERRED"] == [0, 1]


def test_coverage_ambiguity_and_unresolved_rates():
    ext = lab("external", origin="builtin")
    pairs = [
        (ext, Prediction("EXTERNAL", origin="builtin")),
        (ext, Prediction("EXTERNAL", origin="stdlib")),
        (ext, Prediction("AMBIGUOUS")),
        (ext, Prediction("UNRESOLVED", reason="r")),
    ]
    m = score(pairs)
    assert m.coverage == 0.5 and m.ambiguity_rate == 0.25 and m.unresolved_rate == 0.25
    assert (m.ext_tp, m.ext_fn, m.ext_origin_ok) == (2, 2, 1)


def test_ambiguity_quality_and_unpredicted_sites():
    amb = lab("ambiguous", targets=(T("f"), T("g")))
    m = score([
        (amb, Prediction("AMBIGUOUS", candidates=(T("g"), T("f")))),
        (amb, Prediction("AMBIGUOUS", candidates=(T("f"), T("g"), T("h")))),
        (amb, Prediction("AMBIGUOUS", candidates=(T("f"),))),
        (amb, None),
    ])
    assert (m.amb_labelled, m.amb_equal, m.amb_contains, m.not_predicted) == (3, 1, 2, 1)


def test_prediction_enforces_target_iff_linked():
    with pytest.raises(ValueError):
        Prediction("EXACT")
    with pytest.raises(ValueError):
        Prediction("UNRESOLVED", target=T("f"))
    with pytest.raises(ValueError):
        Prediction("MAYBE")


def test_breakdown_by_tag():
    a = lab("internal", targets=(T("f"),), tier="exact", tags=frozenset({"x"}))
    b = lab("unresolvable", reason="r", tags=frozenset({"x", "y"}))
    out = breakdown([(a, Prediction("EXACT", target=T("f"))), (b, Prediction("EXACT", target=T("f")))],
                    lambda l: l.tags)
    assert out["x"].tp == 1 and out["x"].fp_overlink == 1 and out["y"].n == 1


def test_wilson_interval():
    assert wilson(0, 0) is None
    lo, hi = wilson(50, 100)
    assert 0.40 < lo < 0.41 and 0.59 < hi < 0.60
    assert wilson(100, 100)[1] == pytest.approx(1.0)


# ---------------------------------------------------------------- validator (synthetic fixtures)

def make_fixture(tmp_path: Path, source: str) -> Path:
    d = tmp_path / f"fx{len(list(tmp_path.iterdir()))}"
    d.mkdir()
    (d / "m.py").write_text(source)
    return d


def problems(tmp_path, source):
    d = make_fixture(tmp_path, source)
    return validate(load_facts(d, PYTHON), parse_fixture_labels(d, PYTHON)).problems


def test_validator_accepts_a_fully_labelled_fixture(tmp_path):
    src = "def f():\n    return 1\n\n\ndef g():\n    f()  #=> f | internal m.py::f exact\n"
    assert problems(tmp_path, src) == []


def test_validator_flags_an_unlabelled_call(tmp_path):
    assert any("without a label" in p for p in problems(tmp_path, "def f():\n    f()\n"))


def test_validator_flags_a_label_without_a_call(tmp_path):
    src = "def f():\n    return 1  #=> f | internal m.py::f exact\n"
    assert any("without a raw reference" in p for p in problems(tmp_path, src))


def test_validator_flags_a_target_that_does_not_exist(tmp_path):
    src = "def g():\n    f()  #=> f | internal m.py::nope exact\n"
    assert any("does not exist" in p for p in problems(tmp_path, src))
    src = "def f():\n    pass\n\n\ndef g():\n    f()  #=> f | internal m.py::f@99 exact\n"
    assert any("starts at" in p for p in problems(tmp_path, src))


def test_validator_flags_a_stale_gap_tag(tmp_path):
    src = "def f():\n    pass\n\n\ndef g():\n    f()  #=> f | internal m.py::f exact | gap=E9\n"
    assert any("gap=E9" in p for p in problems(tmp_path, src))


# ---------------------------------------------------------------- the committed fixtures

@pytest.mark.parametrize("fixture", FIXTURE_DIRS, ids=lambda p: p.name)
def test_every_fixture_is_consistent_with_the_extractor(fixture):
    rep = validate(load_facts(fixture, PYTHON), parse_fixture_labels(fixture, PYTHON))
    assert rep.problems == []


def test_no_label_depends_on_an_extractor_gap_any_more():
    """E1 (lambda bodies) was the only gap; new gaps must be tagged gap=EN and listed here."""
    _, problems_, missing = collect(name_only)
    assert problems_ == []
    assert missing == []


def test_corpus_has_the_hazards_the_design_requires():
    labels = [l for d in FIXTURE_DIRS for l in parse_fixture_labels(d, PYTHON)]
    tags = set().union(*(l.tags for l in labels))
    required = {"class_scope_not_visible", "closure", "own_root", "multiple_roots", "constructor", "self_method",
                "super", "c3_mro", "inherited_method", "local_instance", "annotation", "union_type", "decorated",
                "wildcard", "wildcard_external", "name_trap", "shadows_builtin", "conditional_definitions",
                "partial_target", "failed_target", "monkeypatched", "needs_E2"}
    assert required <= tags, required - tags
    assert {l.verdict for l in labels} == {"internal", "external", "ambiguous", "unresolvable"}


def test_name_only_baseline_overlinks_and_misses_builtins():
    """Documents why the baseline is a baseline: it links where it must not and cannot classify externals."""
    pairs, problems_, _ = collect(name_only)
    assert problems_ == []
    m = score(pairs)
    assert m.fp_overlink > 0 and m.ext_tp == 0 and m.recall < 0.8
