"""
Tier B command line (run from backend/):

  python3 -m tests.benchmarks.resolution.tier_b.cli sample   --corpus DIR --package anyio --seed 7 --calls 35 --imports 8 --bases 4
  python3 -m tests.benchmarks.resolution.tier_b.cli agree    --corpus DIR --package anyio A.jsonl B.jsonl
  python3 -m tests.benchmarks.resolution.tier_b.cli evaluate --corpus DIR --package anyio --labels final.jsonl --split test
  python3 -m tests.benchmarks.resolution.tier_b.cli describe --corpus DIR --package anyio

`--corpus DIR` contains one directory per package, each holding the package source as installed (DIR/anyio/anyio/*.py).
Third-party code is read only, never committed; manifests and labels (ids, verdicts, targets) are.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..harness.baseline import name_only
from ..harness.languages import LANGUAGES
from ..harness.raw import load_facts
from ..harness.resolver_predictor import resolver_predictor
from . import agreement as ag
from . import evaluate as ev_
from .labels_io import load_labels
from .sampling import SampleSpec, sample_sites, site_key, split_of
from .sheets import write_sheet

HERE = Path(__file__).parent


def facts_of(corpus: Path, package: str, language: str = "python"):
    return load_facts(corpus / package, LANGUAGES[language])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["sample", "agree", "evaluate", "describe"])
    ap.add_argument("files", nargs="*")
    ap.add_argument("--corpus", required=True)
    ap.add_argument("--package", required=True)
    ap.add_argument("--language", default="python", choices=sorted(LANGUAGES))
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--calls", type=int, default=35)
    ap.add_argument("--imports", type=int, default=8)
    ap.add_argument("--bases", type=int, default=4)
    ap.add_argument("--labels")
    ap.add_argument("--split", choices=["dev", "test"])
    ap.add_argument("--out", help="directory for the labelling sheet (default: current directory)")
    args = ap.parse_args(argv)
    from app.resolution.registry import RESOLVER_CLASSES, load_resolver
    for name in RESOLVER_CLASSES:                      # registers each language's own reason codes before labels are read
        load_resolver(name)
    corpus = Path(args.corpus)
    facts = facts_of(corpus, args.package, args.language)

    if args.command == "sample":
        sites = sample_sites(facts, SampleSpec(args.seed, args.calls, args.imports, args.bases))
        manifests = HERE / "manifests"
        manifests.mkdir(parents=True, exist_ok=True)
        manifest = {"package": args.package, "seed": args.seed, "spec": [args.calls, args.imports, args.bases],
                    "sites": [{"id": site_key(s), "split": split_of(site_key(s), args.seed)} for s in sites]}
        (manifests / f"{args.package}.json").write_text(json.dumps(manifest, indent=1) + "\n")
        write_sheet(Path(args.out or ".") / f"{args.package}.sheet.jsonl", facts, sites, args.seed)
        print(f"{len(sites)} sites sampled ({sum(1 for s in sites if split_of(site_key(s), args.seed) == 'dev')} dev)")
        return 0
    if args.command == "agree":
        a, b = (load_labels(Path(f), facts) for f in args.files[:2])
        r = ag.compare(a, b)
        print(json.dumps({"n": r.n, "verdict_agreement": round(r.verdict_agreement, 3),
                          "kappa_verdict": None if r.kappa_verdict is None else round(r.kappa_verdict, 3),
                          "full_agreement": round(r.full_agreement, 3), "disagreements": r.disagreements}, indent=1))
        return 0
    if args.command == "describe":
        print(json.dumps(ev_.describe(facts), indent=1))
        return 0
    labels = load_labels(Path(args.labels), facts)
    for name, pred in (("resolver", resolver_predictor), ("name-only", name_only)):
        ev = ev_.evaluate(facts, labels, pred, seed=args.seed, split=args.split)
        rep = ev_.report(ev)
        print(f"## {args.package} / {name} / split={ev.split}")
        print(ev_.metrics_table([("all", rep["all"])] + [(k, m) for k, m in rep["by_kind"].items()]
                                + [(f"call:{k}", m) for k, m in rep["by_call_kind"].items()]))
        print("calibration:", ev_.calibration(rep["all"]))
        if name == "resolver":
            print("errors:\n" + "\n".join(ev_.errors(ev)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
