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

from sqlalchemy import text, update
from sqlalchemy.orm import Session

from database.models import Scan

from . import planner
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
    dirty_files: int = 0                         # files re-resolved by this run
    stage_a: bool = False                        # all imports were re-resolved first (the file set changed)
    imports_write: WriteStats = field(default_factory=WriteStats)
    calls_write: WriteStats = field(default_factory=WriteStats)
    bases: Counter = field(default_factory=Counter)             # status of each base-class reference
    overrides: int = 0
    hierarchy_write: HierarchyWriteStats = field(default_factory=HierarchyWriteStats)

    def as_json(self) -> dict:
        return {"languages": list(self.languages), "resolver_version": self.version, "files": self.files,
                "dirty_files": self.dirty_files, "stage_a": self.stage_a,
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


@dataclass
class ChangeSet:
    """What a scan changed in the snapshot (from `PersistStats`): files added/rewritten, and whether the file set changed."""
    changed_file_ids: set = field(default_factory=set)
    path_set_changed: bool = False


ANALYZE_TABLES = ("files", "symbols", "function_calls", "imports", "relationships", "reference_candidates")


def refresh_statistics(db: Session) -> None:
    """
    ANALYZE the tables resolution reads and writes. After a bulk insert PostgreSQL's statistics are stale until
    autovacuum catches up, and with them the planner picks catastrophic plans (measured: a 110-row UPDATE took 12 s
    on a 20k-call repository before ANALYZE and 2 ms after). Cheap (sampling), allowed inside a transaction.
    """
    db.execute(text("ANALYZE " + ", ".join(ANALYZE_TABLES)))


def coverage_counts(db: Session, repo_id: uuid.UUID, snapshot_id: uuid.UUID) -> dict:
    """Snapshot-wide counts of stored resolution by status (not just what this run touched)."""
    out: dict = {}
    for kind, table, col in (("calls", "function_calls", "source_file_id"), ("imports", "imports", "file_id")):
        rows = db.execute(text(f"""SELECT t.resolution, count(*) FROM {table} t JOIN files f ON f.repo_id = t.repo_id AND f.file_id = t.{col}
                                   WHERE f.repo_id = :r AND f.snapshot_id = :s GROUP BY t.resolution"""),
                          {"r": repo_id, "s": snapshot_id}).all()
        out[kind] = {k: v for k, v in rows}
    return out


def resolve_incremental(db: Session, repo_id: uuid.UUID, snapshot_id: uuid.UUID, *, changes: Optional[ChangeSet] = None,
                        languages: Optional[Iterable[str]] = None, scan_id: uuid.UUID | None = None,
                        full: bool = False) -> ResolutionStats:
    """
    Re-resolve what a change can have affected and store only what differs (see planner.py for why that set is sound).
    `changes=None` means "unknown": the file set is assumed to have changed. `full=True` re-resolves everything.
    Flush-only; the caller owns the transaction. A snapshot with files no registered resolver owns is not an error:
    those references stay PENDING.
    """
    present = snapshot_languages(db, repo_id, snapshot_id)
    wanted = present if languages is None else present & set(languages)
    out = ResolutionStats()
    for cls in resolvers_for(wanted):
        langs = tuple(l for l in cls.languages if l in present)
        view = load_layer(db, repo_id, snapshot_id, langs, with_calls=cls.handles_calls)
        resolver = cls(view)
        all_files = set(view.files)
        st = ResolverStats(cls.name, langs, cls.version, files=len(all_files),
                           files_incomplete=sum(1 for f in view.files.values() if not f.complete))

        if full:
            dirty = set(all_files)
        else:
            dirty = (set(changes.changed_file_ids) & all_files if changes else set()) | (
                planner.stale_files(db, repo_id, snapshot_id, langs, cls.version) & all_files)
        stage_a = full or changes is None or changes.path_set_changed
        if stage_a and cls.path_set_sensitive:
            dirty = set(all_files)

        imports_all = None
        if stage_a:
            # the file set may have changed: a module that was missing or ambiguous can now resolve differently
            imports_all = resolver.resolve_imports(None)
            w = write_import_results(db, repo_id, view.imports.keys(), imports_all, version=cls.version)
            st.imports_write = w
            dirty |= {view.imports[i].file_id for i in w.changed_ids}
            st.stage_a = True
        if not full and dirty and dirty != all_files:
            deps = planner.load_dependencies(db, repo_id, snapshot_id, langs)
            for src, targets in resolver.implicit_dependencies().items():
                deps.deps[src] |= targets
            dirty = planner.reverse_closure(dirty, deps) & all_files
        st.dirty_files = len(dirty)

        if not dirty:
            for r in (imports_all or {}).values():
                st.imports[r.status] += 1
                if r.reason:
                    st.import_reasons[r.reason] += 1
            out.resolvers[cls.name] = st
            continue

        if imports_all is None:
            imports = resolver.resolve_imports(dirty)
            st.imports_write = write_import_results(db, repo_id, view.imports.keys(), imports, version=cls.version)
        else:
            imports = {i: r for i, r in imports_all.items() if view.imports[i].file_id in dirty}
        for r in imports.values():
            st.imports[r.status] += 1
            if r.reason:
                st.import_reasons[r.reason] += 1

        if cls.handles_calls:
            calls = resolver.resolve_calls(dirty)
            for r in calls.values():
                st.calls[r.status] += 1
                if r.reason:
                    st.call_reasons[r.reason] += 1
            st.calls_write = write_call_results(db, repo_id, view.calls.keys(), calls, version=cls.version)
        if cls.handles_hierarchy:
            hierarchy = resolver.resolve_hierarchy(dirty)
            for b in hierarchy.bases:
                st.bases[b.resolution.status] += 1
            st.overrides = len(hierarchy.overrides)
            known = [s.symbol_id for s in view.symbols.values() if s.file_id in dirty]
            st.hierarchy_write = write_hierarchy(db, repo_id, view.symbols.keys(), hierarchy, version=cls.version,
                                                 owned_symbol_ids=known)
        out.resolvers[cls.name] = st

    if scan_id is not None:
        db.execute(update(Scan).where(Scan.scan_id == scan_id, Scan.repo_id == repo_id)
                   .values(resolution_stats=out.as_json()))
    return out


def resolve_snapshot(db: Session, repo_id: uuid.UUID, snapshot_id: uuid.UUID, *,
                     languages: Optional[Iterable[str]] = None, scan_id: uuid.UUID | None = None) -> ResolutionStats:
    """Resolve every reference of the snapshot from scratch (and store only what differs). Idempotent."""
    return resolve_incremental(db, repo_id, snapshot_id, languages=languages, scan_id=scan_id, full=True)
