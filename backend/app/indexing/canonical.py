"""
Canonical dump of one snapshot: every fact a retrieval endpoint can show, in a form that does not depend on generated
ids or timestamps, so two snapshots (an incrementally maintained one and a fresh full index of the same commit) can be
compared for exact equality (docs/23, section 7).

Covered: every column of files, symbols, parameters, variables, imports, function_calls, unresolved_references,
entity_references, relationships and reference_candidates, including source locations, metadata, the generated search
vector, resolution status/method/reason/version and the full evidence documents. Only ids, `repo_id`, `snapshot_id` and
the three timestamps (`created_at`, `updated_at`, `resolved_at`) are excluded; ids are replaced by what they point to
(a file path, a symbol key, the identity of the parent reference).
"""
from __future__ import annotations

import json
import re
import uuid
from collections import Counter

from sqlalchemy import text
from sqlalchemy.orm import Session

TABLES = ("files", "symbols", "parameters", "variables", "imports", "function_calls", "unresolved_references",
          "entity_references", "relationships", "reference_candidates")

_PK = {"files": "file_id", "symbols": "symbol_id", "parameters": "parameter_id", "variables": "variable_id",
       "imports": "import_id", "function_calls": "call_id", "unresolved_references": "reference_id",
       "entity_references": "ref_id", "relationships": "relationship_id", "reference_candidates": "candidate_id"}
_DROP = {"repo_id", "snapshot_id", "created_at", "updated_at", "resolved_at"}
_FILE_REFS = {"file_id", "source_file_id", "target_file_id", "candidate_file_id"}
_SYMBOL_REFS = {"parent_symbol_id", "source_symbol_id", "target_symbol_id", "candidate_symbol_id"}
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

_SCOPE_FILES = "SELECT file_id FROM files WHERE repo_id = :r AND snapshot_id = :s"
_SCOPE_SYMBOLS = f"SELECT symbol_id FROM symbols WHERE file_id IN ({_SCOPE_FILES})"
_SCOPE_CALLS = f"SELECT call_id FROM function_calls WHERE source_file_id IN ({_SCOPE_FILES})"
_SCOPE_IMPORTS = f"SELECT import_id FROM imports WHERE file_id IN ({_SCOPE_FILES})"
_SCOPE_REFS = f"SELECT ref_id FROM entity_references WHERE file_id IN ({_SCOPE_FILES})"

_QUERIES = {
    "files": "SELECT to_jsonb(t) FROM files t WHERE t.repo_id = :r AND t.snapshot_id = :s",
    "symbols": f"SELECT to_jsonb(t) FROM symbols t WHERE t.file_id IN ({_SCOPE_FILES})",
    "parameters": f"SELECT to_jsonb(t) FROM parameters t WHERE t.symbol_id IN ({_SCOPE_SYMBOLS})",
    "variables": f"SELECT to_jsonb(t) FROM variables t WHERE t.file_id IN ({_SCOPE_FILES})",
    "imports": f"SELECT to_jsonb(t) FROM imports t WHERE t.file_id IN ({_SCOPE_FILES})",
    "function_calls": f"SELECT to_jsonb(t) FROM function_calls t WHERE t.source_file_id IN ({_SCOPE_FILES})",
    "unresolved_references": f"SELECT to_jsonb(t) FROM unresolved_references t WHERE t.source_symbol_id IN ({_SCOPE_SYMBOLS})",
    "entity_references": f"SELECT to_jsonb(t) FROM entity_references t WHERE t.file_id IN ({_SCOPE_FILES})",
    "relationships": (f"SELECT to_jsonb(t) FROM relationships t WHERE t.source_file_id IN ({_SCOPE_FILES}) "
                      f"OR t.source_symbol_id IN ({_SCOPE_SYMBOLS})"),
    "reference_candidates": (f"SELECT to_jsonb(t) FROM reference_candidates t WHERE t.call_id IN ({_SCOPE_CALLS}) "
                             f"OR t.import_id IN ({_SCOPE_IMPORTS}) OR t.ref_id IN ({_SCOPE_REFS})"),
}


def _canon(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def _layered_queries() -> dict[str, str]:
    """The same queries with the file scope replaced by effective_files(:s): a PR's own files plus MAIN's unreplaced ones."""
    scope = "SELECT file_id FROM effective_files(:s)"
    return {t: q.replace(_SCOPE_FILES, scope) for t, q in _QUERIES.items()} | {
        "files": "SELECT to_jsonb(t) FROM effective_files(:s) t"}


def dump_snapshot(db: Session, repo_id, snapshot_id, *, layered: bool = False) -> dict[str, list[str]]:
    """
    `layered=True` dumps a PR layer as its readers see it: the effective files, their stored rows, with the PR's overrides
    applied (app/indexing/overlay_view.py). Per-layer bookkeeping (`change_type`, `old_path`) is normalised, since a file the
    PR replaced is a MODIFIED row there and a BASE row in a fresh index of the same tree.
    """
    p = {"r": repo_id, "s": snapshot_id}
    raw = {t: [row[0] for row in db.execute(text(q), p)] for t, q in (_layered_queries() if layered else _QUERIES).items()}
    if layered:
        from app.indexing.overlay_view import apply_overrides
        res = [dict(r._mapping) for r in db.execute(text("SELECT * FROM pr_resolution_overrides WHERE pr_snapshot_id = :s"), p)]
        edg = [dict(r._mapping) for r in db.execute(text("SELECT * FROM pr_edge_overrides WHERE pr_snapshot_id = :s"), p)]
        raw = apply_overrides(raw, [{**r, "ref_id": str(r["ref_id"])} for r in res],
                              [{**r, "source_symbol_id": str(r["source_symbol_id"])} for r in edg], repo_id=repo_id)
        for r in raw["files"]:
            r["change_type"], r["old_path"] = "BASE", None

    files = {r["file_id"]: r["file_path"] for r in raw["files"]}
    symbols = {r["symbol_id"]: _canon([files.get(r["file_id"]), r["parser_symbol_id"], r["qualified_name"],
                                       r["symbol_type"], r["start_line"]]) for r in raw["symbols"]}
    names = {**files, **symbols}

    def scrub(value):
        if isinstance(value, str):
            return names.get(value, "<unknown-id>") if _UUID.match(value) else value
        if isinstance(value, list):
            return [scrub(v) for v in value]
        if isinstance(value, dict):
            return {k: scrub(v) for k, v in value.items()}
        return value

    def identity(table: str, r: dict) -> str:
        if table == "function_calls":
            return _canon(["call", files.get(r["source_file_id"]), symbols.get(r["source_symbol_id"]), r["called_name"],
                           r["receiver"], r["call_kind"], r["line_number"], scrub(r["arguments"])])
        if table == "imports":
            return _canon(["import", files.get(r["file_id"]), r["module_name"], r["imported_name"], r["alias"],
                           r["line_number"]])
        return _canon(["ref", files.get(r["file_id"]), r["ref_kind"], r["ref_name"], r["qualifier"], r["line_number"]])

    parents = {}
    for table, key in (("function_calls", "call_id"), ("imports", "import_id"), ("entity_references", "ref_id")):
        for r in raw[table]:
            parents[r[key]] = identity(table, r)

    out: dict[str, list[str]] = {}
    for table in TABLES:
        rows = []
        for r in raw[table]:
            d = {}
            for k, v in r.items():
                if k in _DROP or k == _PK[table]:
                    continue
                if table == "parameters" and k == "symbol_id":
                    d[k] = symbols.get(v)
                elif k in _FILE_REFS:
                    d[k] = files.get(v) if v else None
                elif k in _SYMBOL_REFS:
                    d[k] = symbols.get(v) if v else None
                elif k in ("call_id", "import_id", "ref_id") and table == "reference_candidates":
                    d[k] = parents.get(v) if v else None
                elif table == "variables" and k == "symbol_id":
                    d[k] = symbols.get(v) if v else None
                else:
                    d[k] = scrub(v)
            rows.append(_canon(d))
        out[table] = sorted(rows)
    return out


def diff_dumps(a: dict[str, list[str]], b: dict[str, list[str]], limit: int = 6) -> list[str]:
    """Human-readable differences (a = incremental, b = fresh); empty when the dumps are identical."""
    lines: list[str] = []
    for table in TABLES:
        ca, cb = Counter(a[table]), Counter(b[table])
        if ca == cb:
            continue
        only_a, only_b = list((ca - cb).elements()), list((cb - ca).elements())
        lines.append(f"{table}: {len(only_a)} only in incremental, {len(only_b)} only in fresh")
        lines += [f"   incremental: {row[:400]}" for row in only_a[:limit]]
        lines += [f"   fresh:       {row[:400]}" for row in only_b[:limit]]
    return lines


def tree_digest(entries: dict[str, str]) -> str:
    """Digest of {path: blob sha}: equal digests mean equal indexed trees."""
    import hashlib
    h = hashlib.sha256()
    for path in sorted(entries):
        h.update(path.encode("utf-8", "surrogateescape") + b"\0" + entries[path].encode() + b"\n")
    return h.hexdigest()
