"""
The symbol delta of a change: which symbols were added, removed, changed in contract, or changed in body (docs/23, 5.4).

A symbol is identified by (qualified name, type, ordinal among symbols with that name and type in the file), so an
overload whose signature changes is a CONTRACT change, not a removal plus an addition. Two fingerprints per symbol:

  * contract: every declaration column except positions, body hash, complexity and docstring (`digests.symbol_digest`
    semantics), plus its parameters and its parent's qualified name;
  * body: the stored `body_hash` (a hash of the exact source text of the body: nothing here treats whitespace or
    comments as irrelevant) and the body-describing `extra` keys.

Equality of both fingerprints is the only thing that prunes a symbol (stop rule 1). When a fingerprint cannot be
established (no body hash, e.g. markup entities) the symbol is seeded UNCERTAIN instead of being dropped, and a changed
file in which no symbol differs is itself seeded UNCERTAIN: module-level code and comments are not symbol bodies, and
equivalence cannot be established for them in every language.
"""
from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.indexing.digests import _BODY_EXTRA, _h

from .graph import simple_name
from .propagate import BEHAVIOR, CONTRACT, Seed, State

ADDED, REMOVED, CONTRACT_CHANGED, BODY_CHANGED = "ADDED", "REMOVED", "CONTRACT_CHANGED", "BODY_CHANGED"


@dataclass
class SymFp:
    symbol_id: uuid.UUID
    qualified_name: str
    name: str
    symbol_type: str
    start_line: int | None
    contract: str
    body: str | None


@dataclass
class FileFp:
    path: str
    file_id: uuid.UUID
    blob: str | None
    parse_status: str
    language: str | None = None
    symbols: dict[tuple, SymFp] = field(default_factory=dict)


def fingerprints(db: Session, repo_id, snapshot_id, paths: list[str], *, own_rows_only: bool = False) -> dict[str, FileFp]:
    """Fingerprints of the files at `paths` as the layer of `snapshot_id` sees them (or, with `own_rows_only`, only
    the snapshot's own rows: the overlay of a PR)."""
    if not paths:
        return {}
    src = ("(SELECT * FROM files WHERE snapshot_id = :s)" if own_rows_only else "effective_files(:s)")
    p = {"r": repo_id, "s": snapshot_id, "paths": list(paths)}
    files = {r.file_id: FileFp(r.file_path, r.file_id, r.git_blob_sha, r.parse_status, r.language) for r in db.execute(text(
        f"SELECT file_id, file_path, git_blob_sha, parse_status, language FROM {src} f WHERE f.repo_id = :r AND f.file_path = ANY(:paths)"), p)}
    if not files:
        return {}
    ids = list(files)
    params: dict[uuid.UUID, list] = defaultdict(list)
    for r in db.execute(text("""SELECT symbol_id, parameter_name, parameter_type, default_value, position, parameter_kind
                                FROM parameters WHERE repo_id = :r AND symbol_id IN (SELECT symbol_id FROM symbols
                                WHERE repo_id = :r AND file_id = ANY(:f))"""), {"r": repo_id, "f": ids}):
        params[r.symbol_id].append((r.position, r.parameter_name, r.parameter_type, r.default_value, r.parameter_kind))
    rows = db.execute(text("""SELECT y.symbol_id, y.file_id, y.parent_symbol_id, y.symbol_name, y.qualified_name,
                                     y.symbol_type, y.signature, y.return_type, y.visibility, y.is_public, y.is_test,
                                     y.extra, y.body_hash, y.start_line
                              FROM symbols y WHERE y.repo_id = :r AND y.file_id = ANY(:f)
                              ORDER BY y.file_id, y.qualified_name, y.symbol_type, y.start_line NULLS FIRST, y.symbol_id"""),
                      {"r": repo_id, "f": ids}).all()
    qn = {r.symbol_id: r.qualified_name for r in rows}
    seen: dict[tuple, int] = defaultdict(int)
    for r in rows:
        extra = r.extra or {}
        contract = _h([r.symbol_name, r.qualified_name, r.symbol_type, r.signature, r.return_type, r.visibility, r.is_public,
                       r.is_test, {k: v for k, v in extra.items() if k not in _BODY_EXTRA}, sorted(params[r.symbol_id], key=str),
                       qn.get(r.parent_symbol_id)])
        body = _h([r.body_hash, {k: v for k, v in extra.items() if k in _BODY_EXTRA}]) if r.body_hash else None
        base = (r.file_id, r.qualified_name, r.symbol_type)
        key = (r.qualified_name, r.symbol_type, seen[base])
        seen[base] += 1
        files[r.file_id].symbols[key] = SymFp(r.symbol_id, r.qualified_name, r.symbol_name, r.symbol_type, r.start_line,
                                              contract, body)
    return {f.path: f for f in files.values()}


@dataclass
class Change:
    kind: str                                 # ADDED | REMOVED | CONTRACT_CHANGED | BODY_CHANGED | FILE_*
    path: str
    sym: SymFp | None = None                  # the symbol (old one for REMOVED/changed, new one for ADDED)
    body_changed: bool = False                # CONTRACT_CHANGED: the body differs too
    body_unknown: bool = False                # no body hash on one side: equivalence cannot be established


def classify(old: dict[str, FileFp], new: dict[str, FileFp], paths: list[str]) -> list[Change]:
    out: list[Change] = []
    for path in paths:
        o, n = old.get(path), new.get(path)
        if o is None and n is None:
            continue
        if n is None:                                              # file deleted
            out.append(Change("FILE_DELETED", path))
            out.extend(Change(REMOVED, path, s) for s in o.symbols.values())
            continue
        if o is None:                                              # file added
            out.append(Change("FILE_ADDED", path))
            out.extend(Change(ADDED, path, s) for s in n.symbols.values())
            continue
        symbol_changes = 0
        for key in sorted(set(o.symbols) | set(n.symbols)):
            a, b = o.symbols.get(key), n.symbols.get(key)
            if b is None:
                out.append(Change(REMOVED, path, a)); symbol_changes += 1
            elif a is None:
                out.append(Change(ADDED, path, b)); symbol_changes += 1
            elif a.contract != b.contract:
                unknown = a.body is None or b.body is None
                out.append(Change(CONTRACT_CHANGED, path, a, body_changed=a.body != b.body, body_unknown=unknown))
                symbol_changes += 1
            elif a.body != b.body or a.body is None:
                # a missing body hash on either side means equivalence cannot be established
                out.append(Change(BODY_CHANGED, path, a, body_unknown=a.body is None or b.body is None)); symbol_changes += 1
        if o.blob != n.blob and symbol_changes == 0:
            out.append(Change("FILE_CHANGED", path))               # outside any symbol: module-level code, comments, whitespace
        if o.parse_status != n.parse_status:
            out.append(Change("FILE_STATUS", path))
    return out


def seeds_for(changes: list[Change], *, old_file_node: dict[str, str]) -> list[Seed]:
    """Seeds on the OLD graph. `old_file_node[path]` is the old file id (None for added files)."""
    seeds: list[Seed] = []
    for c in changes:
        s = c.sym
        if c.kind == ADDED:
            seeds.append(Seed(("N", s.name), CONTRACT, State.IMPACTED, f"added {s.qualified_name}", s.name))
        elif c.kind == REMOVED:
            node = ("S", str(s.symbol_id))
            seeds.append(Seed(node, CONTRACT, State.IMPACTED, f"removed {s.qualified_name}", s.name))
            seeds.append(Seed(node, BEHAVIOR, State.IMPACTED, f"removed {s.qualified_name}", s.name))
        elif c.kind == CONTRACT_CHANGED:
            node = ("S", str(s.symbol_id))
            seeds.append(Seed(node, CONTRACT, State.IMPACTED, f"contract of {s.qualified_name} changed", s.name))
            if c.body_changed or c.body_unknown:                  # its own behaviour may differ as well
                seeds.append(Seed(node, BEHAVIOR, State.UNCERTAIN if c.body_unknown else State.IMPACTED,
                                  f"contract and body of {s.qualified_name} changed", s.name))
        elif c.kind == BODY_CHANGED:
            seeds.append(Seed(("S", str(s.symbol_id)), BEHAVIOR, State.UNCERTAIN if c.body_unknown else State.IMPACTED,
                              f"body of {s.qualified_name} changed" if not c.body_unknown else
                              f"{s.qualified_name} changed (no body hash: equivalence cannot be established)", s.name))
        elif c.kind in ("FILE_CHANGED", "FILE_STATUS"):
            fid = old_file_node.get(c.path)
            if fid:
                seeds.append(Seed(("F", fid), BEHAVIOR, State.UNCERTAIN,
                                  "file changed outside any symbol body (equivalence cannot be established)"
                                  if c.kind == "FILE_CHANGED" else "file parse status changed"))
        elif c.kind == "FILE_DELETED":
            fid = old_file_node.get(c.path)
            if fid:
                seeds.append(Seed(("F", fid), CONTRACT, State.IMPACTED, "file deleted"))
                seeds.append(Seed(("F", fid), BEHAVIOR, State.IMPACTED, "file deleted"))
        elif c.kind == "FILE_ADDED":
            stem = simple_name(c.path.rsplit(".", 1)[0])
            if stem:
                seeds.append(Seed(("N", stem), CONTRACT, State.IMPACTED, "file added", stem))
    return seeds
