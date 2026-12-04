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
RESOLVER_VERSION = 3          # 1: first release; 2: value exports (`exports.k = Symbol()`, `export default <expr>`) link the file;
                              # 3: TypeScript files are read as context (mixed repositories, doc 17 section 7)


class JavaScriptResolver(LanguageResolver):
    name = "javascript"
    languages = ("javascript",)
    context_languages = ("typescript",)
    version = RESOLVER_VERSION
    handles_calls = True
    handles_hierarchy = True

    # the pieces, so a sibling language (TypeScript) replaces only what differs
    scopes_cls, index_cls, imports_cls, calls_cls = Scopes, ModuleIndex, ImportResolver, CallResolver

    def __init__(self, view: LayerView):
        super().__init__(view)
        self.scopes = self.scopes_cls(view)
        self.index = self.index_cls(view)
        self.imports = self.imports_cls(view, self.index, self.scopes)
        self.calls = self.calls_cls(view, self.imports, self.scopes)

    def resolve_imports(self, files=None) -> dict[uuid.UUID, Resolution]:
        return self.imports.resolve_all(files)

    def resolve_calls(self, files=None) -> dict[uuid.UUID, Resolution]:
        return self.calls.resolve_all(files)

    def resolve_hierarchy(self, files=None) -> HierarchyResult:
        return self.hierarchy(files)

    def hierarchy(self, files=None) -> HierarchyResult:
        return resolve_hierarchy(self.view, self.calls.classes, files)
