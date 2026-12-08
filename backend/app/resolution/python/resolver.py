"""PythonResolver: the LanguageResolver for Python (imports R2, name-based calls R3, classes R4, typed receivers R5)."""
from __future__ import annotations

import uuid

from ..base import LanguageResolver
from ..layer import LayerView
from ..types import HierarchyResult, Resolution
from .calls import CallResolver
from .hierarchy import resolve_hierarchy
from .imports import ImportResolver
from .modules import ModuleIndex

# Bump when the resolver's behaviour changes: rows with an older version are resolved again (doc 08, section 9).
RESOLVER_VERSION = 4                 # 1: imports; 2: + name calls (R3); 3: + classes, hierarchy (R4); 4: + typed receivers (R5)


class PythonResolver(LanguageResolver):
    name = "python"
    languages = ("python",)
    version = RESOLVER_VERSION
    handles_calls = True
    handles_hierarchy = True

    def __init__(self, view: LayerView):
        super().__init__(view)
        self.index = ModuleIndex(view)
        self.imports = ImportResolver(view, self.index)
        self.calls = CallResolver(view, self.imports)

    def resolve_imports(self, files=None) -> dict[uuid.UUID, Resolution]:
        return self.imports.resolve_all(files)

    def resolve_calls(self, files=None) -> dict[uuid.UUID, Resolution]:
        return self.calls.resolve_all(files)

    def resolve_hierarchy(self, files=None) -> HierarchyResult:
        return resolve_hierarchy(self.view, self.calls.classes, files)
