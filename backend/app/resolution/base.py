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
from typing import ClassVar, Optional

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
    #: True when a file's results can depend on WHICH files exist without any import or evidence naming them (a name looked
    #: up in a namespace). A removed file leaves no trace to find its dependents by, so adding or deleting any file
    #: re-resolves every file of this resolver's languages (editing one still re-resolves only its dependents).
    path_set_sensitive: ClassVar[bool] = False

    def __init__(self, view: LayerView):
        self.view = view

    @abstractmethod
    def resolve_imports(self, files: Optional[set[uuid.UUID]] = None) -> dict[uuid.UUID, Resolution]:
        """
        One Resolution per import row of the view, keyed by `import_id`. `files` restricts the result to rows whose
        SOURCE file is in the set (incremental resolution); the whole view is still the evidence. Results must be a
        pure function of the view: the same facts give the same results whatever subset is asked for.
        """

    def implicit_dependencies(self) -> dict[uuid.UUID, set[uuid.UUID]]:
        """
        Files a file's results can depend on WITHOUT naming them in its evidence: name lookups that go through a
        namespace rather than an import (a class of the same package, an on-demand import). Without this a file added to
        or edited in such a namespace would not re-resolve the unchanged files that can now see (or no longer see) it.
        file -> files it implicitly depends on. Default: none.
        """
        return {}

    def resolve_calls(self, files: Optional[set[uuid.UUID]] = None) -> dict[uuid.UUID, Resolution]:
        """One Resolution per call row (restricted to source `files` when given), keyed by `call_id`. Optional."""
        return {}

    def resolve_hierarchy(self, files: Optional[set[uuid.UUID]] = None) -> HierarchyResult:
        """What every base class / interface reference denotes (and which methods override which) for classes defined
        in `files` (all when None). Optional."""
        return HierarchyResult()
