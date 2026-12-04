"""TypeScript scopes: the JavaScript rules, with two additions. Interfaces and type aliases live in the TYPE space only (a
call never names one, so `interface Foo` next to `const Foo` is not a clash), and overload signatures plus their
implementation are one declaration."""
from __future__ import annotations

from ..javascript.scopes import Decl, Scopes

TYPE_ONLY = ("INTERFACE", "TYPE_ALIAS")


def collapse_overloads(symbols: list) -> list:
    """Overload signatures (tag `overload`) and the implementation are one function: keep the implementation, or the first
    signature of a set that has none (an ambient `declare function`)."""
    if len(symbols) < 2:
        return symbols
    impl = [s for s in symbols if "overload" not in s.tags]
    sigs = [s for s in symbols if "overload" in s.tags]
    if not sigs:
        return symbols
    if len(impl) == 1:
        return impl
    if not impl:
        return sigs[:1]
    return symbols


class TsScopes(Scopes):
    module_symbol_types = ("FUNCTION", "CLASS", "METHOD", "INTERFACE", "TYPE_ALIAS", "ENUM", "NAMESPACE")
    local_symbol_types = ("FUNCTION", "CLASS", "INTERFACE", "TYPE_ALIAS", "ENUM", "NAMESPACE")

    def refine(self, decls: list[Decl], space: str) -> list[Decl]:
        out = []
        for d in decls:
            if space == "type" and (d.kind in ("variable", "param") or (d.kind == "symbol" and d.symbol.type in ("FUNCTION", "METHOD"))):
                continue                                         # a const, parameter or function is not a type
            if d.kind == "symbol" and space == "value" and d.symbol.type in TYPE_ONLY:
                continue
            if d.kind == "import" and space == "value" and d.imp.is_type_checking:
                continue                                         # `import type { X }` binds types only
            out.append(d)
        # merge overload sets (and interface declarations that merge) per level and name
        by_key: dict[tuple, list[Decl]] = {}
        for d in out:
            if d.kind == "symbol":
                by_key.setdefault((d.level, d.symbol.name), []).append(d)
        keep = list(out)
        for group in by_key.values():
            if len(group) > 1:
                chosen = collapse_overloads([d.symbol for d in group])
                if all(d.symbol.type == "INTERFACE" for d in group):
                    chosen = chosen[:1]                          # declaration merging: one interface
                ids = {s.symbol_id for s in chosen}
                keep = [d for d in keep if not (d.kind == "symbol" and (d.level, d.symbol.name) == (group[0].level, group[0].symbol.name)
                                                and d.symbol.symbol_id not in ids)]
        return keep
