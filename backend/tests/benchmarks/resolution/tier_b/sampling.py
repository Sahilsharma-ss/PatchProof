"""
Blind sampling of reference sites from a real repository (design doc 08, section 14, Tier B).

BLIND means the draw depends only on the extractor's raw facts: it never runs, imports or looks at the resolver, so no
result can influence which sites get labelled. Sampling is seeded and deterministic. Sites are also split into a
DEV part (may be used while building) and a TEST part (looked at once per release candidate) by a hash of their id.
"""
from __future__ import annotations

import hashlib
import random
from collections import defaultdict
from dataclasses import dataclass

from ..harness.raw import FixtureFacts, Site

DEV_PERCENT = 30
MAX_PER_FILE = 4


def site_key(site: Site | tuple) -> str:
    """A stable string id: path:line:kind:key#index."""
    p, line, kind, key, idx = site.id if isinstance(site, Site) else site
    return f"{p}:{line}:{kind}:{key}#{idx}"


def split_of(key: str, seed: int) -> str:
    h = int(hashlib.sha256(f"{seed}|{key}".encode()).hexdigest()[:8], 16)
    return "dev" if h % 100 < DEV_PERCENT else "test"


@dataclass(frozen=True)
class SampleSpec:
    seed: int
    calls: int
    imports: int
    bases: int


def sample_sites(facts: FixtureFacts, spec: SampleSpec) -> list[Site]:
    """
    Calls: spread over files (at most MAX_PER_FILE per file) and over call kinds in proportion to their share.
    Imports and bases: spread over files. Deterministic for (facts, spec).
    """
    rng = random.Random(spec.seed)
    by_kind: dict[str, list[Site]] = defaultdict(list)
    for s in sorted(facts.sites, key=lambda s: s.id):
        by_kind[s.ref_kind].append(s)

    def draw(pool: list[Site], n: int) -> list[Site]:
        pool = list(pool)
        rng.shuffle(pool)
        per_file: dict[str, int] = defaultdict(int)
        out: list[Site] = []
        for s in pool:
            if len(out) >= n:
                break
            if per_file[s.path] >= MAX_PER_FILE:
                continue
            per_file[s.path] += 1
            out.append(s)
        return out

    calls = by_kind.get("call", [])
    kinds: dict[str, list[Site]] = defaultdict(list)
    for s in calls:
        kinds[s.call_kind or "OTHER"].append(s)
    picked: list[Site] = []
    total = len(calls) or 1
    quota = {k: max(1, round(spec.calls * len(v) / total)) for k, v in kinds.items()}
    for k in sorted(kinds):
        picked += draw(kinds[k], quota[k])
    picked = picked[: spec.calls] if len(picked) > spec.calls else picked
    picked += draw(by_kind.get("import", []), spec.imports)
    picked += draw(by_kind.get("base", []), spec.bases)
    return sorted(picked, key=lambda s: s.id)
