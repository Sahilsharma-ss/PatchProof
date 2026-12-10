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
from .sink import (EdgeWriteStats, HierarchyWriteStats, WriteStats, write_call_results, write_edges, write_hierarchy,
                   write_import_results, write_reference_results)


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
    refs: Counter = field(default_factory=Counter)             # entity references: status -> count
    ref_reasons: Counter = field(default_factory=Counter)
    refs_write: WriteStats = field(default_factory=WriteStats)
    edges: int = 0
    edges_write: EdgeWriteStats = field(default_factory=EdgeWriteStats)
    has_refs: bool = False                                     # the resolver handles references or edges (extra keys below)

    def as_json(self) -> dict:
        return {"languages": list(self.languages), "resolver_version": self.version, "files": self.files,
                "dirty_files": self.dirty_files, "stage_a": self.stage_a,
                "files_incomplete": self.files_incomplete, "imports": dict(self.imports),
                "import_reasons": dict(self.import_reasons), "calls": dict(self.calls),
                "call_reasons": dict(self.call_reasons), "bases": dict(self.bases), "overrides": self.overrides,
                **({"references": dict(self.refs), "reference_reasons": dict(self.ref_reasons), "edges": self.edges}
                   if self.has_refs else {}),
                "rows_written": {"imports": self.imports_write.changed, "calls": self.calls_write.changed,
                                 **({"references": self.refs_write.changed,
                                     "edges": self.edges_write.added + self.edges_write.updated + self.edges_write.removed}
                                    if self.has_refs else {}),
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
    # Of `changed_file_ids`, the files whose DECLARATIONS changed. None = unknown: every changed file is assumed to have
    # changed its interface (the conservative, original behaviour). A file that changed only inside bodies is re-resolved
    # itself but does not pull the files that depend on it into the dirty set (app/indexing/digests.py).
    interface_changed_file_ids: Optional[set] = None
    # Names of symbols added, removed or reshaped: references that mention them are re-resolved even if they never
    # consulted the changed file (a new or changed candidate can alter an EXACT result, e.g. by making it ambiguous).
    changed_names: set = field(default_factory=set)


ANALYZE_TABLES = ("files", "symbols", "function_calls", "imports", "relationships", "reference_candidates",
                  "entity_references")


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
    for kind, table, col in (("calls", "function_calls", "source_file_id"), ("imports", "imports", "file_id"),
                             ("references", "entity_references", "file_id")):
        rows = db.execute(text(f"""SELECT t.resolution, count(*) FROM {table} t JOIN files f ON f.repo_id = t.repo_id AND f.file_id = t.{col}
                                   WHERE f.repo_id = :r AND f.snapshot_id = :s GROUP BY t.resolution"""),
                          {"r": repo_id, "s": snapshot_id}).all()
        out[kind] = {k: v for k, v in rows}
    return out


def previous_resolution_failed(db: Session, repo_id: uuid.UUID, snapshot_id: uuid.UUID) -> bool:
    """
    Whether the latest finished scan of this snapshot recorded a resolver failure. Such a scan committed its facts but
    rolled resolution back to a savepoint, so references (and, after an incremental change, their dependents) may hold
    stale or PENDING state: the next scan must re-resolve the snapshot even when no file changed.
    """
    return bool(db.scalar(text("""
        SELECT (resolution_stats ? 'error') FROM scans
        WHERE repo_id = :r AND snapshot_id = :s AND status IN ('COMPLETED', 'COMPLETED_WITH_ERRORS')
        ORDER BY completed_at DESC NULLS LAST, started_at DESC LIMIT 1"""), {"r": repo_id, "s": snapshot_id}))


def _layer_sql(db: Session, repo_id: uuid.UUID, snapshot_id: uuid.UUID) -> str:
    """SQL condition on files alias `f` for "belongs to this layer" (a PR layer reads through effective_files)."""
    kind = db.scalar(text("SELECT kind FROM snapshots WHERE repo_id = :r AND snapshot_id = :s"), {"r": repo_id, "s": snapshot_id})
    return "f.file_id IN (SELECT file_id FROM effective_files(:s))" if kind == "PR" else "f.snapshot_id = :s"


def _has_reference_work(db: Session, repo_id: uuid.UUID, snapshot_id: uuid.UUID, cls) -> bool:
    """
    A resolver that owns only entity references has nothing to do (and nothing to clean up) when the snapshot has none of its kinds and no stored edge of its
    types: it is not even loaded. This keeps a Python-only or JavaScript-only repository exactly as cheap as before the cross-language resolvers existed.
    """
    in_layer = _layer_sql(db, repo_id, snapshot_id)
    if db.scalar(text(f"""SELECT EXISTS (SELECT 1 FROM entity_references e JOIN files f ON f.repo_id = e.repo_id AND f.file_id = e.file_id
                         WHERE f.repo_id = :r AND {in_layer} AND e.ref_kind = ANY(:k))"""),
                 {"r": repo_id, "s": snapshot_id, "k": list(cls.reference_kinds)}):
        return True
    if cls.handles_edges and cls.edge_types:
        return bool(db.scalar(text(f"""SELECT EXISTS (SELECT 1 FROM relationships x JOIN symbols y ON y.repo_id = x.repo_id AND y.symbol_id = x.source_symbol_id
                                      JOIN files f ON f.repo_id = y.repo_id AND f.file_id = y.file_id
                                      WHERE f.repo_id = :r AND {in_layer} AND x.relationship_type = ANY(:t))"""),
                              {"r": repo_id, "s": snapshot_id, "t": list(cls.edge_types)}))
    return False


def resolve_incremental(db: Session, repo_id: uuid.UUID, snapshot_id: uuid.UUID, *, changes: Optional[ChangeSet] = None,
                        languages: Optional[Iterable[str]] = None, scan_id: uuid.UUID | None = None,
                        full: bool = False, overlay=None) -> ResolutionStats:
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
        if cls.handles_references and not cls.handles_imports and not _has_reference_work(db, repo_id, snapshot_id, cls):
            continue
        langs = tuple(l for l in cls.languages if l in present)
        ctx = tuple(l for l in cls.context_languages if l in present and l not in langs)
        view = load_layer(db, repo_id, snapshot_id, langs, with_calls=cls.handles_calls,
                          with_refs=cls.handles_references,
                          ref_kinds=(cls.reference_kinds + cls.context_reference_kinds) if cls.handles_references else None,
                          context_languages=ctx, index_all_files=cls.index_all_files)
        resolver = cls(view)
        all_files = set(view.files)
        st = ResolverStats(cls.name, langs, cls.version, files=len(all_files),
                           files_incomplete=sum(1 for f in view.files.values() if not f.complete))
        st.has_refs = cls.handles_references or cls.handles_edges
        kinds = cls.reference_kinds if cls.handles_references else ()
        # a context file is a dependency like any other: when it changes, the files that read it re-resolve
        changed_ids = set(changes.changed_file_ids) if changes else set()
        gated = changes is not None and changes.interface_changed_file_ids is not None
        iface_ids = set(changes.interface_changed_file_ids) if gated else changed_ids
        if full:
            dirty = set(all_files)
            seeds = set(all_files)
        else:
            stale = planner.stale_files(db, repo_id, snapshot_id, langs, cls.version, ref_kinds=kinds,
                                        edge_types=cls.edge_types if cls.handles_edges else ()) & all_files
            dirty = (changed_ids & all_files) | stale
            # Files whose dependents must be re-resolved too. A body-only file is "stale" merely because its own fresh
            # references are PENDING; that must not pull in everything that depends on it. (If it were stale for an older
            # resolver version, its dependents carry that version too and are stale by themselves.)
            body_only = (changed_ids - iface_ids) if gated else set()
            seeds = (iface_ids & all_files) | (stale - body_only)
            if gated and changes.changed_names:
                named = planner.files_mentioning_names(db, repo_id, snapshot_id, langs, changes.changed_names, ref_kinds=kinds)
                dirty |= (named & all_files)                      # re-resolved, but their own facts did not change
        stage_a = full or changes is None or changes.path_set_changed
        if stage_a and cls.path_set_sensitive:
            dirty = set(all_files)

        imports_all = None
        if stage_a and cls.handles_imports:
            # the file set may have changed: a module that was missing or ambiguous can now resolve differently
            imports_all = resolver.resolve_imports(all_files if view.context_file_ids else None)
            w = write_import_results(db, repo_id, view.imports.keys(), imports_all, version=cls.version, overlay=overlay)
            st.imports_write = w
            dirty |= {view.imports[i].file_id for i in w.changed_ids}
            seeds |= {view.imports[i].file_id for i in w.changed_ids}
        refs_all = None
        if stage_a and cls.handles_references:
            # same reasoning for references: a script, a stylesheet, a table that was missing may exist now
            refs_all = resolver.resolve_references(all_files if view.context_file_ids else None)
            w = write_reference_results(db, repo_id, view.references.keys(), refs_all, version=cls.version, overlay=overlay)
            st.refs_write = w
            dirty |= {view.references[i].file_id for i in w.changed_ids}
            seeds |= {view.references[i].file_id for i in w.changed_ids}
        st.stage_a = stage_a
        # a changed context file (another language's, read-only here) dirties the files that depend on it
        ctx_changed = iface_ids & view.context_file_ids
        if not full and (dirty or ctx_changed) and dirty != all_files:
            deps = planner.load_dependencies(db, repo_id, snapshot_id, langs, ref_kinds=kinds)
            for src, targets in resolver.implicit_dependencies().items():
                deps.deps[src] |= targets
            dirty = (planner.reverse_closure(seeds | ctx_changed, deps) | dirty) & all_files
        st.dirty_files = len(dirty)

        if not dirty:
            for r in (imports_all or {}).values():
                st.imports[r.status] += 1
                if r.reason:
                    st.import_reasons[r.reason] += 1
            for r in (refs_all or {}).values():
                st.refs[r.status] += 1
                if r.reason:
                    st.ref_reasons[r.reason] += 1
            out.resolvers[cls.name] = st
            continue

        if cls.handles_imports:
            if imports_all is None:
                imports = resolver.resolve_imports(dirty)
                st.imports_write = write_import_results(db, repo_id, view.imports.keys(), imports, version=cls.version, overlay=overlay)
            else:
                imports = {i: r for i, r in imports_all.items() if view.imports[i].file_id in dirty}
            for r in imports.values():
                st.imports[r.status] += 1
                if r.reason:
                    st.import_reasons[r.reason] += 1

        if cls.handles_references:
            if refs_all is None:
                refs = resolver.resolve_references(dirty)
                st.refs_write = write_reference_results(db, repo_id, view.references.keys(), refs, version=cls.version, overlay=overlay)
            else:
                refs = {i: r for i, r in refs_all.items() if view.references[i].file_id in dirty}
            for r in refs.values():
                st.refs[r.status] += 1
                if r.reason:
                    st.ref_reasons[r.reason] += 1

        if cls.handles_edges:
            edge_result = resolver.resolve_edges(dirty)
            st.edges = len(edge_result.edges)
            owned = [s.symbol_id for s in view.symbols.values() if s.file_id in dirty]
            st.edges_write = write_edges(db, repo_id, view.symbols.keys(), edge_result, edge_types=cls.edge_types,
                                         version=cls.version, owned_symbol_ids=owned, overlay=overlay)

        if cls.handles_calls:
            calls = resolver.resolve_calls(dirty)
            for r in calls.values():
                st.calls[r.status] += 1
                if r.reason:
                    st.call_reasons[r.reason] += 1
            st.calls_write = write_call_results(db, repo_id, view.calls.keys(), calls, version=cls.version, overlay=overlay)
        if cls.handles_hierarchy:
            hierarchy = resolver.resolve_hierarchy(dirty)
            for b in hierarchy.bases:
                st.bases[b.resolution.status] += 1
            st.overrides = len(hierarchy.overrides)
            known = [s.symbol_id for s in view.symbols.values() if s.file_id in dirty]
            st.hierarchy_write = write_hierarchy(db, repo_id, view.symbols.keys(), hierarchy, version=cls.version,
                                                 owned_symbol_ids=known, overlay=overlay)
        out.resolvers[cls.name] = st

    if scan_id is not None:
        db.execute(update(Scan).where(Scan.scan_id == scan_id, Scan.repo_id == repo_id)
                   .values(resolution_stats=out.as_json()))
    return out


def resolve_snapshot(db: Session, repo_id: uuid.UUID, snapshot_id: uuid.UUID, *,
                     languages: Optional[Iterable[str]] = None, scan_id: uuid.UUID | None = None) -> ResolutionStats:
    """Resolve every reference of the snapshot from scratch (and store only what differs). Idempotent."""
    return resolve_incremental(db, repo_id, snapshot_id, languages=languages, scan_id=scan_id, full=True)
