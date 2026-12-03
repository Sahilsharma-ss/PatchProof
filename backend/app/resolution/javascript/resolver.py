"""JavaScriptResolver: the LanguageResolver for JavaScript (imports/exports, calls, classes; no other language)."""
from __future__ import annotations

import uuid

from ..base import LanguageResolver
from ..layer import LayerView
from ..types import HierarchyResult, Resolution
from .calls import CallResolver
from .hierarchy import resolve_hierarchy
from .imports import ImportResolver
from .modules import ModuleIndex
from .scopes import Scopes

# Bump when behaviour changes: rows with an older version are resolved again (doc 10).
RESOLVER_VERSION = 2          # 1: first release; 2: value exports (`exports.k = Symbol()`, `export default <expr>`) link the file


class JavaScriptResolver(LanguageResolver):
    name = "javascript"
    languages = ("javascript",)
    version = RESOLVER_VERSION
    handles_calls = True
    handles_hierarchy = True

    def __init__(self, view: LayerView):
        super().__init__(view)
        self.scopes = Scopes(view)
        self.index = ModuleIndex(view)
        self.imports = ImportResolver(view, self.index, self.scopes)
        self.calls = CallResolver(view, self.imports, self.scopes)

    def resolve_imports(self, files=None) -> dict[uuid.UUID, Resolution]:
        return self.imports.resolve_all(files)

    def resolve_calls(self, files=None) -> dict[uuid.UUID, Resolution]:
        return self.calls.resolve_all(files)

    def resolve_hierarchy(self, files=None) -> HierarchyResult:
        return resolve_hierarchy(self.view, self.calls.classes, files)
