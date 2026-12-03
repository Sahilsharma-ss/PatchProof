"""
The contract every language resolver implements. Shared code (loader, sink, service, retrieval, the dependency
graph views, the benchmark harness) talks to resolvers only through this class and the types in `types.py` /
`layer.py`; it never imports a language package and never branches on a language name.

Adding a language = (1) an extractor in app/services/parser (+ its entry in EXTRACTOR_CLASSES / versions.py),
(2) a subclass of LanguageResolver registered in `registry.RESOLVER_CLASSES`, (3) a benchmark language descriptor
and labelled fixtures under tests/benchmarks/resolution. See docs/08_Reference_Resolution_Design.md section 19.
"""
from __future__ import annotations

import uuid
from abc import ABC, abstractmethod
from typing import ClassVar

from .layer import LayerView
from .types import HierarchyResult, Resolution


class LanguageResolver(ABC):
    #: registry key (usually the language name; JavaScript and TypeScript would share one resolver)
    name: ClassVar[str]
    #: values of `files.language` this resolver owns. A layer view contains only these files.
    languages: ClassVar[tuple[str, ...]]
    #: bump when behaviour changes: stored results with an older version are resolved again
    version: ClassVar[int]
    #: True when `resolve_calls` is implemented (the loader then also reads calls and parameters)
    handles_calls: ClassVar[bool] = False
    #: True when `resolve_hierarchy` is implemented (base classes / interfaces and overrides)
    handles_hierarchy: ClassVar[bool] = False

    def __init__(self, view: LayerView):
        self.view = view

    @abstractmethod
    def resolve_imports(self) -> dict[uuid.UUID, Resolution]:
        """One Resolution per import row of the view, keyed by `import_id`."""

    def resolve_calls(self) -> dict[uuid.UUID, Resolution]:
        """One Resolution per call row of the view, keyed by `call_id`. Optional."""
        return {}

    def resolve_hierarchy(self) -> HierarchyResult:
        """What every base class / interface reference denotes, and which methods override which. Optional."""
        return HierarchyResult()
