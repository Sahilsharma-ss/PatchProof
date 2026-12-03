"""
Resolve the references of one snapshot and store the results. Language-independent orchestration: it asks the
registry which resolvers own the languages present in the snapshot and drives each through the LanguageResolver
contract; it never names a language.
"""
from __future__ import annotations

import uuid
from collections import Counter
from dataclasses import dataclass, field
from typing import Iterable, Optional

from sqlalchemy import update
from sqlalchemy.orm import Session

from database.models import Scan

from .loader import load_layer, snapshot_languages
from .registry import resolvers_for
from .sink import HierarchyWriteStats, WriteStats, write_call_results, write_hierarchy, write_import_results


@dataclass
class ResolverStats:
    resolver: str
    languages: tuple[str, ...]
    version: int
    files: int = 0
    files_incomplete: int = 0                    # PARTIAL or FAILED: negative results about them are not trusted
    imports: Counter = field(default_factory=Counter)          # status -> count
    import_reasons: Counter = field(default_factory=Counter)   # reason_code -> count
    calls: Counter = field(default_factory=Counter)
    call_reasons: Counter = field(default_factory=Counter)
    imports_write: WriteStats = field(default_factory=WriteStats)
    calls_write: WriteStats = field(default_factory=WriteStats)
    bases: Counter = field(default_factory=Counter)             # status of each base-class reference
    overrides: int = 0
    hierarchy_write: HierarchyWriteStats = field(default_factory=HierarchyWriteStats)

    def as_json(self) -> dict:
        return {"languages": list(self.languages), "resolver_version": self.version, "files": self.files,
                "files_incomplete": self.files_incomplete, "imports": dict(self.imports),
                "import_reasons": dict(self.import_reasons), "calls": dict(self.calls),
                "call_reasons": dict(self.call_reasons), "bases": dict(self.bases), "overrides": self.overrides,
                "rows_written": {"imports": self.imports_write.changed, "calls": self.calls_write.changed,
                                 "hierarchy_edges": self.hierarchy_write.edges_added + self.hierarchy_write.edges_updated
                                 + self.hierarchy_write.edges_removed}}


@dataclass
class ResolutionStats:
    resolvers: dict[str, ResolverStats] = field(default_factory=dict)

    def as_json(self) -> dict:
        return {"resolvers": {k: v.as_json() for k, v in self.resolvers.items()}}


def resolve_snapshot(db: Session, repo_id: uuid.UUID, snapshot_id: uuid.UUID, *,
                     languages: Optional[Iterable[str]] = None, scan_id: uuid.UUID | None = None) -> ResolutionStats:
    """
    Resolve every reference of the snapshot's files (optionally only those in `languages`) against the
    snapshot's own files and store the results. Idempotent: unchanged facts produce unchanged rows. Flush-only; the
    caller commits. Whole-snapshot for now; the dirty-set planner (design doc 08, section 9) arrives with R6.
    A snapshot with files no registered resolver owns is not an error: those references stay PENDING.
    """
    present = snapshot_languages(db, repo_id, snapshot_id)
    wanted = present if languages is None else present & set(languages)
    out = ResolutionStats()
    for cls in resolvers_for(wanted):
        langs = tuple(l for l in cls.languages if l in present)
        view = load_layer(db, repo_id, snapshot_id, langs, with_calls=cls.handles_calls)
        resolver = cls(view)
        st = ResolverStats(cls.name, langs, cls.version, files=len(view.files),
                           files_incomplete=sum(1 for f in view.files.values() if not f.complete))

        imports = resolver.resolve_imports()
        for r in imports.values():
            st.imports[r.status] += 1
            if r.reason:
                st.import_reasons[r.reason] += 1
        st.imports_write = write_import_results(db, repo_id, view.imports.keys(), imports, version=cls.version)

        if cls.handles_calls:
            calls = resolver.resolve_calls()
            for r in calls.values():
                st.calls[r.status] += 1
                if r.reason:
                    st.call_reasons[r.reason] += 1
            st.calls_write = write_call_results(db, repo_id, view.calls.keys(), calls, version=cls.version)
        if cls.handles_hierarchy:
            hierarchy = resolver.resolve_hierarchy()
            for b in hierarchy.bases:
                st.bases[b.resolution.status] += 1
            st.overrides = len(hierarchy.overrides)
            st.hierarchy_write = write_hierarchy(db, repo_id, view.symbols.keys(), hierarchy, version=cls.version)
        out.resolvers[cls.name] = st

    if scan_id is not None:
        db.execute(update(Scan).where(Scan.scan_id == scan_id, Scan.repo_id == repo_id)
                   .values(resolution_stats=out.as_json()))
    return out
