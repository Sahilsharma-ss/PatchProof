"""Python readings of the language-independent facts (the only place that knows Python's import semantics)."""
from __future__ import annotations

from typing import Optional

from ..layer import ImportFacts, SymbolFacts

TYPE_CHECKING_ONLY = "type_checking"


def relative_level(imp: ImportFacts) -> int:
    """Leading dots of `from ..x import y` (0 = absolute); stored by the Python extractor in the import's extra."""
    level = imp.extra.get("level")
    if isinstance(level, int) and not isinstance(level, bool):
        return level
    return len(imp.module) - len(imp.module.lstrip("."))


def bound_name(imp: ImportFacts) -> Optional[str]:
    """The name this statement binds in its scope; None for a star import."""
    if imp.is_star:
        return None
    if imp.name:                                        # from m import n [as a]
        return imp.alias or imp.name
    return imp.alias or imp.module.split(".")[0]        # import a.b.c [as x] binds `a` unless aliased


def global_declarations(symbol: SymbolFacts) -> frozenset[str]:
    return frozenset(symbol.extra.get("global_declarations") or ())


def nonlocal_declarations(symbol: SymbolFacts) -> frozenset[str]:
    return frozenset(symbol.extra.get("nonlocal_declarations") or ())
