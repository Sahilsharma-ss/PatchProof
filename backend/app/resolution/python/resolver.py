"""PythonResolver: the LanguageResolver for Python. R2 resolves imports; call resolution follows in R3."""
from __future__ import annotations

import uuid

from ..layer import LayerView
from ..types import Resolution
from .imports import ImportResolver
from .modules import ModuleIndex

# Bump when the resolver's behaviour changes: rows with an older version are resolved again (doc 08, section 9).
RESOLVER_VERSION = 1


class PythonResolver:
    language = "python"
    version = RESOLVER_VERSION

    def __init__(self, view: LayerView):
        self.view = view
        self.index = ModuleIndex(view)
        self.imports = ImportResolver(view, self.index)

    def resolve_imports(self) -> dict[uuid.UUID, Resolution]:
        return self.imports.resolve_all()
