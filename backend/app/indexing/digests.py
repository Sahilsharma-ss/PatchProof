"""
Declaration digests (docs/23, section 5.4).

`interface_digest(file_row, contents)` hashes everything another file's reference resolution can read from this file:
the module identity and the file's declarations (every symbol column except positions, body hash, complexity and
docstring; imports; module and class variables; parameters). Two versions of a file with the same interface digest
differ only in method/function bodies and positions, so references INTO the file stay valid and the files that depend
on it need no re-resolution (their own references are re-extracted and re-resolved as usual).

The gate is deliberately conservative: it hashes the whole `extra` document of every symbol, and anything it does not
understand makes the digests differ, which only widens the re-resolution set. It is validated by the differential tests
(incremental == fresh full index on random edits and on replayed real histories), not assumed.

Language awareness: nothing here treats whitespace or comments as irrelevant; it never reads text. It compares the
extractor's own structured facts, so a language where whitespace is syntax (Python) is handled by the extractor.
"""
from __future__ import annotations

import hashlib
import json

SYMBOL_DECL = ("parser_symbol_id", "symbol_name", "qualified_name", "symbol_type", "signature", "return_type",
               "visibility", "is_public", "is_test", "extra")
# Keys of a symbol's `extra` that describe what its BODY mentions. They are read only when resolving that symbol's own
# references (the file is re-resolved anyway) and by retrieval; the in-place update rewrites `extra` in full.
_BODY_EXTRA = frozenset({"free_names", "free_name_kinds", "free_name_candidates", "accessed_attributes"})
# Positions are part of the interface on purpose: a stored resolution's evidence quotes the line of the declaration, import
# or variable it consulted, so dependents must be re-resolved when those lines move (found by the differential tests).
_SYMBOL_POSITIONS = ("start_line", "end_line", "decorated_start_line")
_IMPORT = ("module_name", "imported_name", "alias", "line_number", "extra")
_VARIABLE = ("variable_name", "variable_type", "scope", "line_number", "extra")
_PARAMETER = ("parameter_name", "parameter_type", "default_value", "position", "parameter_kind", "extra")
_FILE = ("module_name", "package_name", "language", "is_test", "parse_status")     # status: "incomplete file" evidence
_FILE_EXTRA_POSITIONS = ("start_line", "end_line")            # positions of the whole file: not part of the interface
# Variables the resolvers read from OTHER scopes (module, class, instance attributes); LOCAL ones live inside a body.
_BODY_SCOPE = "LOCAL"


def _h(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def symbol_digest(row: dict, parent_parser_id, *, positions: bool = False) -> str:
    values = [row.get(k) for k in SYMBOL_DECL]
    values[-1] = {k: v for k, v in (values[-1] or {}).items() if k not in _BODY_EXTRA}
    if positions:
        values += [row.get(k) for k in _SYMBOL_POSITIONS]
    return _h([values, parent_parser_id])


def symbol_digests(symbol_rows: list[dict]) -> dict[str, tuple[str, str]]:
    """parser_symbol_id -> (symbol_name, digest) for rows that have a parser id. Rows without one cannot be tracked."""
    pid = {r["symbol_id"]: r.get("parser_symbol_id") for r in symbol_rows}
    return {r["parser_symbol_id"]: (r["symbol_name"], symbol_digest(r, pid.get(r.get("parent_symbol_id"))))
            for r in symbol_rows if r.get("parser_symbol_id")}


def interface_digest(file_row: dict, contents) -> str | None:
    """None when the interface cannot be established (a symbol without a stable parser id): callers then treat it as changed."""
    if any(not r.get("parser_symbol_id") for r in contents.symbols):
        return None
    pid = {r["symbol_id"]: r["parser_symbol_id"] for r in contents.symbols}
    parts = [
        [file_row.get(k) for k in _FILE],
        {k: v for k, v in (file_row.get("extra") or {}).items() if k not in _FILE_EXTRA_POSITIONS},
        sorted(_h([r.get("parser_symbol_id"), symbol_digest(r, pid.get(r.get("parent_symbol_id")), positions=True)])
               for r in contents.symbols),
        sorted(_h([r.get(k) for k in _IMPORT]) for r in contents.imports),
        sorted(_h([r.get(k) for k in _VARIABLE] + [pid.get(r.get("symbol_id"))]) for r in contents.variables
               if r.get("scope") != _BODY_SCOPE),
        sorted(_h([r.get(k) for k in _PARAMETER] + [pid.get(r.get("symbol_id"))]) for r in contents.parameters),
    ]
    return _h(parts)


def changed_symbol_names(old: dict[str, tuple[str, str]], new: dict[str, tuple[str, str]]) -> set[str]:
    """Names of symbols that were added, removed or changed shape between two versions of a file."""
    names: set[str] = set()
    for pid in set(old) | set(new):
        o, n = old.get(pid), new.get(pid)
        if o != n:
            names |= {x[0] for x in (o, n) if x}
    return names
