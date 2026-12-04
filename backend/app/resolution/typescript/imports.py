"""TypeScript import resolution: the JavaScript one, where a name that is both a type and a value is the value, and
overload sets and merged interfaces are one declaration."""
from __future__ import annotations

from ..javascript.imports import ImportResolver
from .scopes import TYPE_ONLY, collapse_overloads


class TsImportResolver(ImportResolver):
    def pick_symbols(self, syms: list, has_value: bool = False) -> list:
        syms = collapse_overloads(syms)
        if has_value and syms and all(s.type in TYPE_ONLY for s in syms):
            return []                                   # `const X = ...` merged with `interface X`: the export is the value
        values = [s for s in syms if s.type not in TYPE_ONLY]
        if values:
            return values
        return syms[:1] if syms and all(s.type == "INTERFACE" for s in syms) else syms
