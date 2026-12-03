"""The Tier B tooling (sampling, sheets, sidecar labels, agreement, evaluation) on a small synthetic repository."""
from __future__ import annotations

import ast
import json
import textwrap
from pathlib import Path

import pytest

from .harness.baseline import name_only
from .harness.languages import PYTHON
from .harness.raw import load_facts
from .harness.resolver_predictor import resolver_predictor
from .tier_b import agreement, cli, evaluate
from .tier_b.labels_io import LabelProblem, load_labels, sites_by_key
from .tier_b.sampling import DEV_PERCENT, MAX_PER_FILE, SampleSpec, sample_sites, site_key, split_of
from .tier_b.sheets import sheet_entry, write_sheet

FILES = {
    "pkg/__init__.py": "",
    "pkg/a.py": "import os\nfrom pkg.b import helper, Thing\n\n\nclass Sub(Thing):\n    pass\n\n\ndef run(x):\n    helper()\n    os.getcwd()\n    x.go()\n    return len([])\n",
    "pkg/b.py": "class Thing:\n    pass\n\n\ndef helper():\n    return 1\n",
    **{f"pkg/m{i}.py": f"from pkg.b import helper\n\n\ndef f{i}():\n" + "".join(f"    helper()\n    g{j}()\n" for j in range(6)) for i in range(5)},
}


@pytest.fixture(scope="module")
def facts(tmp_path_factory):
    root = tmp_path_factory.mktemp("corpus") / "pkgrepo"
    for rel, code in FILES.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(code))
    return load_facts(root, PYTHON)


# ---------------------------------------------------------------------------- sampling

def test_sampling_is_deterministic_per_seed_and_independent_of_the_resolver(facts):
    spec = SampleSpec(7, 12, 4, 1)
    a, b = sample_sites(facts, spec), sample_sites(facts, spec)
    assert [s.id for s in a] == [s.id for s in b]
    assert [s.id for s in sample_sites(facts, SampleSpec(8, 12, 4, 1))] != [s.id for s in a]
    calls = [s for s in a if s.ref_kind == "call"]
    assert len(calls) == 12 and sum(s.ref_kind == "import" for s in a) == 4 and sum(s.ref_kind == "base" for s in a) == 1
    per_file: dict[str, int] = {}
    for s in calls:
        per_file[s.path] = per_file.get(s.path, 0) + 1
    assert max(per_file.values()) <= MAX_PER_FILE and len(per_file) >= 3                   # spread over files


def test_sampling_does_not_touch_the_resolver():
    for module in ("sampling", "sheets"):
        src = (Path(__file__).parent / "tier_b" / f"{module}.py").read_text()
        imports = [n for n in ast.walk(ast.parse(src)) if isinstance(n, (ast.Import, ast.ImportFrom))]
        names = [a.name for n in imports for a in n.names] + [getattr(n, "module", "") or "" for n in imports]
        assert not any("resolution" in (x or "") and "benchmarks" not in (x or "") or "resolver" in (x or "") for x in names), module


def test_split_is_stable_and_roughly_the_configured_share(facts):
    keys = [site_key(s) for s in facts.sites]
    splits = [split_of(k, 7) for k in keys]
    assert splits == [split_of(k, 7) for k in keys] and set(splits) == {"dev", "test"}
    big = [split_of(f"x{i}", 1) for i in range(2000)]
    assert abs(big.count("dev") / 2000 - DEV_PERCENT / 100) < 0.05
    assert [split_of(k, 7) for k in keys] != [split_of(k, 8) for k in keys]                  # the seed changes the split


# ---------------------------------------------------------------------------- sheets

def test_a_sheet_shows_source_context_and_no_resolver_output(facts, tmp_path):
    site = next(s for s in facts.sites if s.ref_kind == "call" and s.key == "helper" and s.path == "pkg/a.py")
    e = sheet_entry(facts, site, 7)
    assert e["id"] == site_key(site) and e["expression"] == "helper" and e["file"] == "pkg/a.py" and e["split"] in ("dev", "test")
    assert any(">" in line and "helper()" in line for line in e["context"])                 # the call line is marked
    forbidden = {"resolution", "status", "target", "evidence", "reason", "resolved", "candidates", "method"}
    assert not forbidden & set(e)
    out = tmp_path / "s.jsonl"
    write_sheet(out, facts, [site], 7)
    assert json.loads(out.read_text())["id"] == e["id"]


# ---------------------------------------------------------------------------- labels

def lines(*entries) -> str:
    return "\n".join(json.dumps(e) for e in entries) + "\n"


def key(facts, path, line, kind, expr, idx=0):
    return site_key((path, line, kind, expr, idx))


def test_sidecar_labels_are_validated_against_the_extractors_facts(facts, tmp_path):
    k = key(facts, "pkg/a.py", 10, "call", "helper")
    good = {"id": k, "verdict": "internal", "target": "pkg/b.py::helper", "tier": "exact"}
    p = tmp_path / "l.jsonl"
    p.write_text(lines(good))
    (lab,) = load_labels(p, facts).values()
    assert lab.verdict == "internal" and lab.targets[0].qualname == "helper" and lab.ref_kind == "call"
    bad = [dict(good, id="nope"), dict(good, verdict="maybe"), dict(good, target="pkg/b.py::missing"), dict(good, tier="sure"),
           {"id": k, "verdict": "external", "origin": "mars"}, {"id": k, "verdict": "ambiguous", "candidates": ["pkg/b.py::helper"]},
           {"id": k, "verdict": "unresolvable", "reason": "because"}]
    for entry in bad:
        p.write_text(lines(entry))
        with pytest.raises(LabelProblem):
            load_labels(p, facts)
    p.write_text(lines(good, good))
    with pytest.raises(LabelProblem):
        load_labels(p, facts)
    p.write_text(lines({"id": k, "verdict": "unresolvable", "reason": "name_not_found"}, {"id": key(facts, "pkg/a.py", 11, "call", "os.getcwd"),
                 "verdict": "external", "origin": "stdlib", "ext_path": "os.getcwd"}))
    assert {l.verdict for l in load_labels(p, facts).values()} == {"unresolvable", "external"}


# ---------------------------------------------------------------------------- agreement

def test_cohens_kappa_matches_hand_computed_values():
    assert agreement.cohen_kappa(list("aabb"), list("aabb")) == 1.0
    assert agreement.cohen_kappa(list("aabb"), list("bbaa")) == -1.0
    # 10 items: observed 0.8, expected 0.5*0.5+0.5*0.5 = 0.5 -> kappa 0.6
    a, b = list("aaaaabbbbb"), list("aaaabbbbba")
    assert agreement.cohen_kappa(a, b) == pytest.approx(0.6)
    assert agreement.cohen_kappa([], []) is None and agreement.cohen_kappa(list("aa"), list("aa")) is None   # no variation


def test_compare_flags_every_disagreement_for_adjudication(facts, tmp_path):
    k1, k2, k3 = (key(facts, "pkg/a.py", n, "call", e) for n, e in ((10, "helper"), (11, "os.getcwd"), (12, "x.go")))
    a = tmp_path / "a.jsonl"
    b = tmp_path / "b.jsonl"
    a.write_text(lines({"id": k1, "verdict": "internal", "target": "pkg/b.py::helper", "tier": "exact"},
                       {"id": k2, "verdict": "external", "origin": "stdlib"}, {"id": k3, "verdict": "unresolvable", "reason": "untyped_receiver"}))
    b.write_text(lines({"id": k1, "verdict": "internal", "target": "pkg/b.py::Thing", "tier": "exact"},      # different target
                       {"id": k2, "verdict": "external", "origin": "third_party"},                          # different origin
                       {"id": k3, "verdict": "unresolvable", "reason": "untyped_receiver"}))
    r = agreement.compare(load_labels(a, facts), load_labels(b, facts))
    assert (r.n, r.verdict_agreement) == (3, 1.0) and r.full_agreement == pytest.approx(1 / 3) and sorted(r.disagreements) == sorted([k1, k2])


# ---------------------------------------------------------------------------- evaluation

def test_evaluation_scores_the_resolver_and_the_baseline_on_sidecar_labels(facts, tmp_path):
    k = lambda line, e: key(facts, "pkg/a.py", line, "call", e)               # noqa: E731
    p = tmp_path / "final.jsonl"
    p.write_text(lines(
        {"id": k(10, "helper"), "verdict": "internal", "target": "pkg/b.py::helper", "tier": "exact"},
        {"id": k(11, "os.getcwd"), "verdict": "external", "origin": "stdlib"},
        {"id": k(12, "x.go"), "verdict": "unresolvable", "reason": "untyped_receiver"},
        {"id": k(13, "len"), "verdict": "external", "origin": "builtin"},
        {"id": key(facts, "pkg/a.py", 5, "base", "Thing"), "verdict": "internal", "target": "pkg/b.py::Thing", "tier": "exact"}))
    labels = load_labels(p, facts)
    ev = evaluate.evaluate(facts, labels, resolver_predictor, seed=7, split=None)
    rep = evaluate.report(ev)
    m = rep["all"]
    assert (m.n, m.tp, m.fp_wrong, m.fp_overlink, m.fn) == (5, 2, 0, 0, 0) and m.ext_tp == 2 and m.precision == 1.0
    assert set(rep["by_kind"]) == {"base", "call"} and set(rep["by_call_kind"]) == {"ATTRIBUTE", "NAME"}
    assert evaluate.errors(ev) == [] and "EXACT" in evaluate.calibration(m)
    base = evaluate.report(evaluate.evaluate(facts, labels, name_only, seed=7, split=None))["all"]
    assert base.ext_tp == 0                                                   # the baseline cannot classify externals
    assert "| all | 5 |" in evaluate.metrics_table([("all", m)])
    dev = evaluate.evaluate(facts, labels, resolver_predictor, seed=7, split="dev")
    test = evaluate.evaluate(facts, labels, resolver_predictor, seed=7, split="test")
    assert len(dev.rows) + len(test.rows) == 5 and not {r.key for r in dev.rows} & {r.key for r in test.rows}


def test_errors_are_listed_with_label_and_resolver_side_by_side(facts, tmp_path):
    p = tmp_path / "wrong.jsonl"
    p.write_text(lines({"id": key(facts, "pkg/a.py", 10, "call", "helper"), "verdict": "internal", "target": "pkg/b.py::Thing", "tier": "exact"}))
    ev = evaluate.evaluate(facts, load_labels(p, facts), resolver_predictor, seed=7, split=None)
    (err,) = evaluate.errors(ev)
    assert "label:" in err and "internal pkg/b.py::Thing" in err and "resolver:  EXACT pkg/b.py::helper" in err
    m = evaluate.report(ev)["all"]
    assert (m.tp, m.fp_wrong, m.fn) == (0, 1, 1)


def test_describe_summarises_every_reference_without_labels(facts):
    d = evaluate.describe(facts)
    assert d["files"] == 8 + 0 and d["calls"]["total"] > 30 and d["imports"]["status"]["EXACT"] >= 5
    assert d["calls"]["status"]["EXTERNAL"] >= 2 and d["bases"]["status"] == {"EXACT": 1} and d["seconds"] >= 0


def test_the_cli_samples_writes_a_manifest_and_a_sheet(facts, tmp_path, monkeypatch, capsys):
    corpus = facts.root.parent.parent / "corpus_cli"
    (corpus / "pkgrepo").parent.mkdir(parents=True, exist_ok=True)
    import shutil
    shutil.copytree(facts.root, corpus / "pkgrepo", dirs_exist_ok=True)
    monkeypatch.setattr(cli, "HERE", tmp_path)
    assert cli.main(["sample", "--corpus", str(corpus), "--package", "pkgrepo", "--seed", "3", "--calls", "6", "--imports", "2",
                     "--bases", "1", "--out", str(tmp_path)]) == 0
    manifest = json.loads((tmp_path / "manifests" / "pkgrepo.json").read_text())
    sheet = [json.loads(l) for l in (tmp_path / "pkgrepo.sheet.jsonl").read_text().splitlines()]
    assert [e["id"] for e in sheet] == [s["id"] for s in manifest["sites"]] and manifest["seed"] == 3 and len(sheet) == 9
    assert "sampled" in capsys.readouterr().out
