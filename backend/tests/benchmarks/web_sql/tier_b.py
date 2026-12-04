"""
Tier B: blind evaluation on real, permissively licensed repositories.

    python3 -m tests.benchmarks.web_sql.tier_b sample  MANIFEST.json OUTDIR [--per-stratum N] [--seed S]
    python3 -m tests.benchmarks.web_sql.tier_b score   MANIFEST.json OUTDIR LABELS.json [LABELS2.json ...]

`sample` resolves every repository in the manifest, draws a seeded stratified sample of reference sites (stratum = repo x kind x
resolver status, so rare outcomes are not drowned) and writes
  OUTDIR/sheet.json  what a labeller sees: id, repo, file, line, kind, name, the source line. NO engine output.
  OUTDIR/key.json    what the engine said (status, reason, target) per id. Labellers must not read it.
`score` reads labels {id: {"links": bool, "target": str|null, "note"?: str, "unsure"?: bool}} and compares. Labels marked unsure are
reported separately and excluded from the headline numbers. Every repo, commit and licence is recorded in the manifest.
"""
from __future__ import annotations

import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

from tests.benchmarks.web_sql.run import LINKED, describe, resolve_all


def _src_line(root: Path, path: str, line) -> str:
    try:
        lines = (root / path).read_text(errors="replace").splitlines()
        return lines[(line or 1) - 1].strip()[:300]
    except Exception:
        return ""


def sample(manifest: Path, out: Path, per_stratum: int = 6, seed: int = 7) -> None:
    man = json.loads(manifest.read_text())
    out.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    sheet, key = [], {}
    for repo in man["repos"]:
        root = Path(repo["path"])
        w, results, _ = resolve_all(root)
        strata: dict = defaultdict(list)
        for rid, res in results.items():
            ref = w.view.references[rid]
            strata[(ref.kind, res.status)].append((rid, ref, res))
        for k in sorted(strata):
            items = sorted(strata[k], key=lambda t: (w.view.path_of(t[1].file_id), t[1].line or 0, t[1].name))
            for rid, ref, res in rng.sample(items, min(per_stratum, len(items))):
                sid = f"{repo['name']}#{len(sheet)}"
                path = w.view.path_of(ref.file_id)
                sheet.append({"id": sid, "repo": repo["name"], "file": path, "line": ref.line, "kind": ref.kind, "name": ref.name, "source": _src_line(root, path, ref.line)})
                tgt = describe(w.view, res.target_symbol_id, res.target_file_id) if res.status in LINKED else None
                key[sid] = {"status": res.status, "reason": res.reason, "target": tgt, "stratum_size": len(strata[k])}
    rng.shuffle(sheet)
    (out / "sheet.json").write_text(json.dumps(sheet, indent=1))
    (out / "key.json").write_text(json.dumps(key, indent=1))
    print(f"sampled {len(sheet)} reference sites from {len(man['repos'])} repos -> {out}")


def _same(label_target, engine_target) -> bool:
    if not label_target or not engine_target:
        return False
    if label_target == engine_target:
        return True
    return ":" not in label_target and engine_target.split(":", 1)[0] == label_target       # a file-only label matches any entity in that file


def score(manifest: Path, out: Path, label_files: list[Path]) -> None:
    key = json.loads((out / "key.json").read_text())
    sheet = {s["id"]: s for s in json.loads((out / "sheet.json").read_text())}
    labels: dict = {}
    for f in label_files:
        labels.update(json.loads(f.read_text()))
    c: Counter = Counter()
    by_kind: dict = defaultdict(Counter)
    problems = []
    for sid, k in key.items():
        lab = labels.get(sid)
        if lab is None:
            c["unlabelled"] += 1
            continue
        if lab.get("unsure"):
            c["unsure"] += 1
            continue
        linked = k["status"] in LINKED
        if lab["links"]:
            outcome = ("correct_link" if _same(lab.get("target"), k["target"]) else "wrong_link") if linked else "missed"
        else:
            outcome = "over_link" if linked else "correct_nonlink"
        c[outcome] += 1
        by_kind[sheet[sid]["kind"]][outcome] += 1
        if outcome in ("wrong_link", "missed", "over_link"):
            problems.append((outcome, sheet[sid], k, lab))
    judged = sum(c[o] for o in ("correct_link", "wrong_link", "missed", "over_link", "correct_nonlink"))
    print("OUTCOMES", dict(c), "judged", judged)
    linked_total = c["correct_link"] + c["wrong_link"] + c["over_link"]
    if linked_total:
        print(f"link precision (stratified sample, not population-weighted): {c['correct_link'] / linked_total:.3f} ({c['correct_link']}/{linked_total})")
    lab_links = c["correct_link"] + c["wrong_link"] + c["missed"]
    if lab_links:
        print(f"link recall    (stratified sample): {c['correct_link'] / lab_links:.3f} ({c['correct_link']}/{lab_links})")
    for kind in sorted(by_kind):
        print(f"  {kind:26} {dict(by_kind[kind])}")
    for o, s, k, lab in problems:
        print(f"{o.upper():11} {s['repo']}:{s['file']}:{s['line']} {s['kind']} {s['name']!r}\n    engine {k['status']} {k['reason']} -> {k['target']}\n    label  links={lab['links']} -> {lab.get('target')}  {lab.get('note', '')}")


if __name__ == "__main__":
    a = sys.argv[1:]
    opts = {a[i]: a[i + 1] for i in range(len(a)) if a[i] in ("--per-stratum", "--seed")}
    pos = [x for i, x in enumerate(a) if not x.startswith("--") and (i == 0 or a[i - 1] not in ("--per-stratum", "--seed"))]
    if pos[0] == "sample":
        sample(Path(pos[1]), Path(pos[2]), int(opts.get("--per-stratum", 6)), int(opts.get("--seed", 7)))
    else:
        score(Path(pos[1]), Path(pos[2]), [Path(p) for p in pos[3:]])
