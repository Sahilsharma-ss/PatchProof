"""JavaResolver: the LanguageResolver for Java (imports, calls, constructors, method references, hierarchy)."""
from __future__ import annotations

import uuid

from ..base import LanguageResolver
from ..layer import LayerView
from ..types import HierarchyResult, Resolution
from .calls import CallResolver
from .engine import Engine
from .hierarchy import resolve_hierarchy
from .imports import ImportResolver

RESOLVER_VERSION = 1


class JavaResolver(LanguageResolver):
    name = "java"
    languages = ("java",)
    version = RESOLVER_VERSION
    handles_calls = True
    handles_hierarchy = True
    path_set_sensitive = True

    def __init__(self, view: LayerView):
        super().__init__(view)
        self.engine = Engine(view)
        self.imports = ImportResolver(view, self.engine)
        self.calls = CallResolver(view, self.engine)

    def implicit_dependencies(self) -> dict[uuid.UUID, set[uuid.UUID]]:
        """A file sees every class of its own package and of each package it imports on demand, with no import naming them."""
        by_package: dict[str, set[uuid.UUID]] = {}
        for f in self.view.files.values():
            by_package.setdefault(f.package or "", set()).add(f.file_id)
        out: dict[uuid.UUID, set[uuid.UUID]] = {}
        for f in self.view.files.values():
            seen = set(by_package.get(f.package or "", ()))
            for imp in self.view.imports_by_file.get(f.file_id, ()):
                if imp.is_star:
                    seen |= by_package.get(imp.module, set())
            seen.discard(f.file_id)
            out[f.file_id] = seen
        return out

    def resolve_imports(self, files=None) -> dict[uuid.UUID, Resolution]:
        return self.imports.resolve_all(files)

    def resolve_calls(self, files=None) -> dict[uuid.UUID, Resolution]:
        return self.calls.resolve_all(files)

    def resolve_hierarchy(self, files=None) -> HierarchyResult:
        return resolve_hierarchy(self.view, self.engine, files)
