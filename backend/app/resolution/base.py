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
from .types import EdgeResult, HierarchyResult, Resolution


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
    #: True when `resolve_edges` is implemented
    handles_edges: ClassVar[bool] = False
    #: relationship types `resolve_edges` produces (and the only ones this resolver ever writes or deletes)
    edge_types: ClassVar[tuple[str, ...]] = ()
    #: True when a file's results can depend on WHICH files exist without any import or evidence naming them (a name looked
    #: up in a namespace). A removed file leaves no trace to find its dependents by, so adding or deleting any file
    #: re-resolves every file of this resolver's languages (editing one still re-resolves only its dependents).
    path_set_sensitive: ClassVar[bool] = False
    #: False for a resolver that owns only entity references (cross-language): it has no import rows to resolve.
    handles_imports: ClassVar[bool] = True
    #: True when `resolve_references` is implemented. The loader then also reads this language's `entity_references`
    #: rows of the kinds in `reference_kinds` (HTML/CSS/SQL references, DOM lookups, embedded SQL ...).
    handles_references: ClassVar[bool] = False
    #: the `ref_kind`s this resolver resolves (and the only ones it ever writes). Two resolvers never share a kind.
    reference_kinds: ClassVar[tuple[str, ...]] = ()
    #: kinds of ANOTHER resolver's references that this one reads as facts (never resolves or writes): the cross-language resolver reads the
    #: `<script>` and `<link>` references of HTML documents to know which documents load which scripts and stylesheets.
    context_reference_kinds: ClassVar[tuple[str, ...]] = ()
    #: languages whose files are read as read-only context (their declarations, not their references): JavaScript sees
    #: TypeScript files and the reverse (design doc 17, section 7). A change to a context file dirties dependents.
    context_languages: ClassVar[tuple[str, ...]] = ()
    #: True when references can name ANY file of the snapshot (a script, a stylesheet, an image, a font): the view then also
    #: lists every other file as a path-only context file (no symbols or other children are read for those).
    index_all_files: ClassVar[bool] = False

    def __init__(self, view: LayerView):
        self.view = view

    @abstractmethod
    def resolve_imports(self, files: Optional[set[uuid.UUID]] = None) -> dict[uuid.UUID, Resolution]:
        """
        One Resolution per import row of the view, keyed by `import_id`. `files` restricts the result to rows whose
        SOURCE file is in the set (incremental resolution); the whole view is still the evidence. Results must be a
        pure function of the view: the same facts give the same results whatever subset is asked for.
        """

    def resolve_references(self, files: Optional[set[uuid.UUID]] = None) -> dict[uuid.UUID, Resolution]:
        """One Resolution per entity-reference row of the view (restricted to source `files` when given), keyed by
        `ref_id`. Optional. Same purity rule as the other resolve methods."""
        return {}

    def resolve_edges(self, files: Optional[set[uuid.UUID]] = None) -> "EdgeResult":
        """Derived symbol-to-symbol edges (a CSS selector matching HTML elements ...) whose source symbol lives in `files`
        (all when None). Optional; see `handles_edges`."""
        return EdgeResult()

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
