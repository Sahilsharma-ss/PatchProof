"""TypeScript class graph: the JavaScript one with overload sets counted as one member."""
from __future__ import annotations

from ..javascript.classes import ClassGraph
from .scopes import collapse_overloads


class TsClassGraph(ClassGraph):
    def collapse(self, defs: list) -> list:
        return collapse_overloads(defs)
