"""
Sidecar label files for repositories we must not modify (JSON lines, one object per site):

  {"id": "<site id>", "verdict": "internal|external|ambiguous|unresolvable",
   "target": "path::qualname[@line]",           internal: the target symbol (or just the file path for a module)
   "tier": "exact|inferred",                     internal only
   "origin": "builtin|stdlib|third_party", "ext_path": "os.path.join",     external only
   "candidates": ["path::qualname", ...],        ambiguous only (at least two)
   "reason": "<reason code>",                    unresolvable only
   "tags": ["..."], "note": "free text"}

`load_labels` turns them into the same `Label` objects the fixture labels use, so scoring is identical, and validates each
against the extractor's facts (the site must exist, internal targets must exist).
"""
from __future__ import annotations

import json
from pathlib import Path

from app.resolution.types import known_reasons

from ..harness.labels import ORIGINS, VERDICTS, Label, LabelError, Target, parse_target
from ..harness.raw import FixtureFacts


class LabelProblem(ValueError):
    pass


def sites_by_key(facts: FixtureFacts) -> dict[str, tuple]:
    from .sampling import site_key
    return {site_key(s): s.id for s in facts.sites}


def _targets_exist(facts: FixtureFacts, t: Target) -> bool:
    if t.path not in facts.files:
        return False
    if t.qualname is None:
        return True
    return any(s.path == t.path and s.qualname == t.qualname and (t.line is None or s.start_line == t.line) for s in facts.symbols)


def parse_entry(facts: FixtureFacts, raw: dict, index: dict[str, tuple]) -> Label:
    site = index.get(raw.get("id"))
    if site is None:
        raise LabelProblem(f"unknown site {raw.get('id')!r}")
    verdict = raw.get("verdict")
    if verdict not in VERDICTS:
        raise LabelProblem(f"{raw['id']}: bad verdict {verdict!r}")
    path, line, kind, key, idx = site
    kw: dict = {}
    try:
        if verdict == "internal":
            if raw.get("tier") not in ("exact", "inferred"):
                raise LabelProblem(f"{raw['id']}: internal needs tier exact|inferred")
            t = parse_target(raw["target"])
            if not _targets_exist(facts, t):
                raise LabelProblem(f"{raw['id']}: target {raw['target']} does not exist in the repository")
            kw = dict(targets=(t,), tier=raw["tier"])
        elif verdict == "external":
            if raw.get("origin") not in ORIGINS:
                raise LabelProblem(f"{raw['id']}: external needs origin in {sorted(ORIGINS)}")
            kw = dict(origin=raw["origin"], ext_path=raw.get("ext_path"))
        elif verdict == "ambiguous":
            cands = tuple(parse_target(c) for c in raw.get("candidates", []))
            if len(cands) < 2 or not all(_targets_exist(facts, c) for c in cands):
                raise LabelProblem(f"{raw['id']}: ambiguous needs two or more existing candidates")
            kw = dict(targets=cands)
        else:
            reason = raw.get("reason")
            if reason not in known_reasons():
                raise LabelProblem(f"{raw['id']}: reason {reason!r} is not in the reason vocabulary")
            kw = dict(reason=reason)
    except (KeyError, LabelError) as exc:
        raise LabelProblem(f"{raw.get('id')}: {exc}") from None
    return Label(facts.name, path, line, kind, key, idx, verdict, tags=frozenset(raw.get("tags") or ()), **kw)


def load_labels(path: Path, facts: FixtureFacts) -> dict[str, Label]:
    from .sampling import site_key
    index = sites_by_key(facts)
    out: dict[str, Label] = {}
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        raw = json.loads(line)
        label = parse_entry(facts, raw, index)
        key = raw["id"]
        if key in out:
            raise LabelProblem(f"{path.name}:{n}: duplicate label for {key}")
        out[key] = label
    return out
