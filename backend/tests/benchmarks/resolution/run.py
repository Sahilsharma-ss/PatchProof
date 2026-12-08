"""
Run the benchmark:
    python -m tests.benchmarks.resolution.run [--language python] [--predictor name-only|resolver] [--fixture NAME]
Prints validation problems first (the run fails on any), then metrics overall and per tag. The `resolver`
predictor runs whatever resolver the registry has for the language; nothing here names a language.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .harness.baseline import name_only
from .harness.languages import LANGUAGES, BenchmarkLanguage
from .harness.labels import parse_fixture_labels
from .harness.metrics import Metrics, breakdown, score
from .harness.resolver_predictor import resolver_predictor
from .harness.raw import load_facts
from .harness.validate import validate

PREDICTORS = {"name-only": name_only, "resolver": resolver_predictor}


def fixture_dirs(lang: BenchmarkLanguage) -> list[Path]:
    return sorted(p for p in lang.fixtures_dir.iterdir() if p.is_dir())


def collect(predictor, only: str | None = None, lang: BenchmarkLanguage | None = None, fixtures: list[Path] | None = None):
    lang = lang or LANGUAGES["python"]
    pairs, problems, missing = [], [], []
    for d in fixtures if fixtures is not None else fixture_dirs(lang):
        if only and d.name != only:
            continue
        labels, facts = parse_fixture_labels(d, lang), load_facts(d, lang)
        rep = validate(facts, labels)
        problems += [f"{d.name}: {p}" for p in rep.problems]
        missing += rep.missing_raw
        sites = {s.id: s for s in facts.sites}
        for l in labels:
            site = sites.get(l.site)
            pairs.append((l, predictor(facts, site) if site else None))
    return pairs, problems, missing


def _pct(x):
    return "  n/a " if x is None else f"{100 * x:5.1f}%"


def _line(name: str, m: Metrics) -> str:
    return (f"{name:<28} n={m.n:<4} P={_pct(m.precision)} R={_pct(m.recall)} F1={_pct(m.f1)} "
            f"cov={_pct(m.coverage)} amb={_pct(m.ambiguity_rate)} unres={_pct(m.unresolved_rate)} "
            f"TP={m.tp} FPw={m.fp_wrong} FPo={m.fp_overlink} FN={m.fn}")


def report(pairs, missing) -> str:
    m = score(pairs)
    m.missing_raw_internal = sum(1 for l in missing if l.verdict == "internal")
    out = [_line("ALL", m)]
    lo_hi = m.interval("precision")
    if lo_hi:
        out.append(f"  precision 95% interval {100 * lo_hi[0]:.1f}-{100 * lo_hi[1]:.1f}%")
    out.append(f"  not predicted: {m.not_predicted}; internal labels whose raw reference the extractor lacks: "
               f"{m.missing_raw_internal}")
    for status, (ok, tot) in sorted(m.linked_by_status.items()):
        out.append(f"  linked {status:<9} correct {ok}/{tot}")
    out.append(f"  external classified {m.ext_tp}/{m.ext_tp + m.ext_fn} (origin right {m.ext_origin_ok}); "
               f"ambiguous labels {m.amb_labelled}: set equal {m.amb_equal}, contained {m.amb_contains}")
    out.append("\nby tag:")
    for tag, mt in breakdown(pairs, lambda l: l.tags).items():
        if mt.n:
            out.append(_line(tag, mt))
    out.append("\nby label verdict:")
    for v, mt in breakdown(pairs, lambda l: [l.verdict]).items():
        if mt.n:
            out.append(_line(v, mt))
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--language", default="python", choices=sorted(LANGUAGES))
    ap.add_argument("--predictor", default="name-only", choices=sorted(PREDICTORS))
    ap.add_argument("--fixture")
    args = ap.parse_args(argv)
    pairs, problems, missing = collect(PREDICTORS[args.predictor], args.fixture, LANGUAGES[args.language])
    if problems:
        print("\n".join(problems))
        return 1
    print(report(pairs, missing))
    return 0


if __name__ == "__main__":
    sys.exit(main())
