"""
Labelling sheets: what a human (or an independent labeller) sees. Deliberately contains NO resolver output and imports
nothing from app.resolution (a test enforces both): the labeller decides from the source alone.
"""
from __future__ import annotations

import json
from pathlib import Path

from ..harness.raw import FixtureFacts, Site
from .sampling import site_key, split_of

CONTEXT_LINES = 4


def _context(root: Path, site: Site) -> list[str]:
    try:
        lines = (root / site.path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    lo, hi = max(1, site.line - CONTEXT_LINES), min(len(lines), site.line + CONTEXT_LINES)
    return [f"{n:>5}{'>' if n == site.line else ' '} {lines[n - 1]}" for n in range(lo, hi + 1)]


def sheet_entry(facts: FixtureFacts, site: Site, seed: int) -> dict:
    entry = {"id": site_key(site), "split": split_of(site_key(site), seed), "file": site.path, "line": site.line,
             "kind": site.ref_kind, "expression": site.key, "context": _context(facts.root, site)}
    if site.ref_kind == "call":
        entry.update(call_kind=site.call_kind, receiver=site.receiver, enclosing_symbol=site.source_symbol)
    elif site.ref_kind == "base":
        entry.update(class_name=site.source_symbol)
    return entry


def write_sheet(path: Path, facts: FixtureFacts, sites: list[Site], seed: int) -> None:
    path.write_text("".join(json.dumps(sheet_entry(facts, s, seed), ensure_ascii=False) + "\n" for s in sites), encoding="utf-8")
