"""
The effective view of a PR layer: how overrides are applied to the rows MAIN stores (docs/23, section 9).

`effective_files(pr)` already says WHICH files are visible (the PR's own files plus MAIN's files that it did not replace or
delete). The rows below those files are MAIN's, unchanged, except where the PR changes how a MAIN row resolves: then an
override replaces the stored result. This module is the single definition of that replacement, as a pure function over row
dictionaries, so the canonical dump (tests) and any future PR retrieval path apply exactly the same rule.

  * call / import / entity-reference overrides replace the stored result columns and the row's candidate list;
  * edge overrides replace, for one source symbol, the relationships of the listed types (and, for the hierarchy scope, the
    unresolved BASE_CLASS references) with the stored complete set.
An override whose target row is not in the effective view is a bug (a result for a row the layer does not contain) and
raises, rather than being ignored.
"""
from __future__ import annotations

import uuid

_RESULT_COLUMNS = ("resolution", "target_symbol_id", "target_file_id", "resolution_method", "reason_code", "candidate_count",
                   "evidence", "resolver_version")
_KIND_TABLE = {"CALL": ("function_calls", "call_id"), "IMPORT": ("imports", "import_id"), "REFERENCE": ("entity_references", "ref_id")}
HIERARCHY_TYPES = ("INHERITS", "IMPLEMENTS", "OVERRIDES")


class OverrideError(RuntimeError):
    pass


def apply_overrides(raw: dict[str, list[dict]], resolution_overrides: list[dict], edge_overrides: list[dict], *, repo_id) -> dict[str, list[dict]]:
    """`raw`: table name -> JSON rows of the effective view's stored facts (modified in a copy). Returns the effective rows."""
    out = {t: list(rows) for t, rows in raw.items()}
    for kind, (table, key) in _KIND_TABLE.items():
        mine = [o for o in resolution_overrides if o["kind"] == kind]
        if not mine:
            continue
        by_id = {r[key]: i for i, r in enumerate(out[table])}
        replaced: set[str] = set()
        new_candidates: list[dict] = []
        for o in mine:
            rid = str(o["ref_id"])
            if rid not in by_id:
                raise OverrideError(f"{kind} override for {rid}, a row that is not in the effective view")
            row = dict(out[table][by_id[rid]])
            for col in _RESULT_COLUMNS:
                if col in row:
                    row[col] = _plain(o.get(col))
            out[table][by_id[rid]] = row
            replaced.add(rid)
            for c in o.get("candidates") or []:
                new_candidates.append({"candidate_id": str(uuid.uuid4()), "repo_id": str(repo_id), key: rid,
                                       **{k: None for k in ("call_id", "import_id", "ref_id") if k != key},
                                       "candidate_symbol_id": c.get("symbol_id"), "candidate_file_id": c.get("file_id"),
                                       "rank": c.get("rank"), "reason": c.get("reason")})
        out["reference_candidates"] = [c for c in out["reference_candidates"] if c.get(key) not in replaced] + new_candidates

    if edge_overrides:
        replace_types: dict[str, set[str]] = {}
        add_edges: list[dict] = []
        bases_replaced: set[str] = set()
        add_bases: list[dict] = []
        symbols = {r["symbol_id"] for r in out["symbols"]}
        for o in edge_overrides:
            src = str(o["source_symbol_id"])
            if src not in symbols:
                raise OverrideError(f"edge override for {src}, a symbol that is not in the effective view")
            types = set(o["edge_types"].split(","))
            replace_types.setdefault(src, set()).update(types)
            for e in o["edges"]:
                add_edges.append({"relationship_id": str(uuid.uuid4()), "repo_id": str(repo_id), "source_file_id": None,
                                  "target_file_id": None, "source_symbol_id": src, "target_symbol_id": e["target_symbol_id"],
                                  "relationship_type": e["relationship_type"], "resolution": e["resolution"],
                                  "resolution_method": e["resolution_method"], "evidence": e["evidence"],
                                  "resolver_version": e["resolver_version"], "line_number": e["line_number"]})
            if types & set(HIERARCHY_TYPES):
                bases_replaced.add(src)
                for b in o["unresolved_bases"]:
                    add_bases.append({"reference_id": str(uuid.uuid4()), "repo_id": str(repo_id), "source_symbol_id": src, **b})
        out["relationships"] = [r for r in out["relationships"] if not (
            r.get("source_symbol_id") in replace_types and r["relationship_type"] in replace_types[r["source_symbol_id"]])] + add_edges
        out["unresolved_references"] = [r for r in out["unresolved_references"] if not (
            r.get("source_symbol_id") in bases_replaced and r.get("reference_type") == "BASE_CLASS")] + add_bases
    return out


def _plain(value):
    return str(value) if isinstance(value, uuid.UUID) else value
