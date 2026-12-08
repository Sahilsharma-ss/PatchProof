"""TypeScriptResolver: the JavaScript resolver's machinery with TypeScript's module resolution, spaces and declared types."""
from __future__ import annotations

from ..javascript.resolver import JavaScriptResolver
from ..types import HierarchyResult
from .calls import TsCallResolver
from .hierarchy import resolve_hierarchy
from .imports import TsImportResolver
from .modules import TsModuleIndex
from .scopes import TsScopes

RESOLVER_VERSION = 2           # 2: JavaScript files are read as context (mixed repositories, doc 17 section 7)


class TypeScriptResolver(JavaScriptResolver):
    name = "typescript"
    languages = ("typescript",)
    context_languages = ("javascript",)
    version = RESOLVER_VERSION
    scopes_cls, index_cls, imports_cls, calls_cls = TsScopes, TsModuleIndex, TsImportResolver, TsCallResolver

    def hierarchy(self, files=None) -> HierarchyResult:
        return resolve_hierarchy(self.view, self.calls, files)
