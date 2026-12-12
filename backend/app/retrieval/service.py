"""
RetrievalService: the single entry point to the retrieval layer, for HTTP routes and for agents.

    access = authorize_repository(db, user_id, github_repo_id)      # or system_access(...) in a job
    with read_transaction(db):                                       # routes do this in a dependency
        service = RetrievalService(db, access)
        service.get_repository_summary()

Query methods are added phase by phase (R1 onward) in the `queries` package and exposed here.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from . import limits
from .access import RepoAccess
from .errors import SnapshotNotReady
from .queries import entities as q_entities
from .queries import graph as q_graph
from .queries import files as q_files
from .queries import references as q_references
from .queries import resolution as q_resolution
from .queries import symbols as q_symbols
from .queries import repository as q_repository
from .queries import source as q_source
from .queries import scans as q_scans
from .queries._common import main_snapshot, snapshot_ref_of
from .schemas import (CalleesResult, CallersResult, CallSiteSearch, DirectoryListing, FileDependenciesResult,
                      FileDependentsResult, HierarchyResult, PossibleCallersResult, ReferenceEvidence, Envelope, FileDetail, FileEntry, ParseProblem, RawCall,
                      RawImport, RepositorySummary, ScanDetail, ScanSummary, SnapshotInfo, SnapshotRef, SourceProbe, SourceSlice,
                      SymbolBrief, SymbolDetail, SymbolMatches, SymbolOutline, SymbolSource)
from .schemas import EntityDetail, EntityRef, EntityRefEvidence, EntityRelations
from .git_source import FetchingSourceReader, GitSourceReader
from .graph_schemas import GraphResult
from .scope import SnapshotScope, resolve_scope


class RetrievalService:
    def __init__(self, db: Session, access: RepoAccess, scope: SnapshotScope | None = None, *,
                 source_reader: GitSourceReader | None = None):
        access.assert_issued()
        self._reader_override = source_reader
        if scope is not None:
            scope.assert_issued_for(access)
        self._db = db
        self._access = access
        self._scope = scope

    @property
    def access(self) -> RepoAccess:
        return self._access

    @property
    def scope(self) -> SnapshotScope:
        """The MAIN snapshot scope, resolved on first use (raises SnapshotNotReady when there is none)."""
        if self._scope is None:
            self._scope = resolve_scope(self._db, self._access)
        return self._scope

    def snapshot_ref(self) -> SnapshotRef:
        s = self.scope
        return SnapshotRef(kind=s.kind, status=s.status, commit_sha=s.commit_sha,
                           branch_name=s.branch_name, indexed_at=s.ready_at)

    # ------------------------------------------------------------------ R1: repository, snapshot, scans

    def _any_snapshot_ref(self) -> SnapshotRef | None:
        snap = main_snapshot(self._db, self._access)
        return snapshot_ref_of(snap) if snap is not None else None

    def get_repository_summary(self) -> Envelope[RepositorySummary]:
        """Metadata plus counts. Works while the snapshot is not ready (then `counts` is null)."""
        data = q_repository.repository_summary(self._db, self._access)
        return Envelope[RepositorySummary](snapshot=self._any_snapshot_ref(), data=data)

    def get_snapshot_info(self, *, check_source: bool = False) -> Envelope[SnapshotInfo]:
        """`check_source=True` adds a point-in-time probe of the Git clone; by default Git is never touched."""
        data = q_repository.snapshot_info(self._db, self._access)
        if data is None:
            raise SnapshotNotReady("NOT_STARTED")
        if check_source:
            snap = main_snapshot(self._db, self._access)
            if snap.status == "READY":
                ok, reason = self._reader().probe(snap.commit_sha)
                data = data.model_copy(update={"source": SourceProbe(checked=True, available=ok, reason=reason)})
            else:
                data = data.model_copy(update={"source": SourceProbe(checked=True, available=False,
                                                                     reason="SNAPSHOT_NOT_READY")})
        return Envelope[SnapshotInfo](snapshot=self._any_snapshot_ref(), data=data)

    def list_scans(self, *, limit: int | None = None, offset: int | None = None,
                   status: str | None = None) -> Envelope[list[ScanSummary]]:
        limit, offset = limits.validate_page(limit, offset)
        rows, page = q_scans.list_scans(self._db, self._access, limit, offset, status)
        return Envelope[list[ScanSummary]](snapshot=self._any_snapshot_ref(), data=rows, page=page)

    def get_scan(self, scan_id: str) -> Envelope[ScanDetail]:
        return Envelope[ScanDetail](snapshot=self._any_snapshot_ref(),
                                    data=q_scans.get_scan(self._db, self._access, scan_id))

    def list_parse_problems(self, *, status: str | None = None, limit: int | None = None,
                            offset: int | None = None) -> Envelope[list[ParseProblem]]:
        """PARTIAL and FAILED files of the READY snapshot, with the parser's message."""
        limit, offset = limits.validate_page(limit, offset)
        rows, page = q_scans.list_parse_problems(self._db, self.scope, status, limit, offset)
        return Envelope[list[ParseProblem]](snapshot=self.snapshot_ref(), data=rows, page=page)

    # ------------------------------------------------------------------ R2: files

    def list_files(self, *, path_prefix: str | None = None, language: str | None = None,
                   parse_status: str | None = None, is_test: bool | None = None, q: str | None = None,
                   limit: int | None = None, offset: int | None = None) -> Envelope[list[FileEntry]]:
        limit, offset = limits.validate_page(limit, offset)
        rows, page = q_files.list_files(self._db, self.scope, path_prefix=path_prefix, language=language,
                                        parse_status=parse_status, is_test=is_test, q=q,
                                        limit=limit, offset=offset)
        return Envelope[list[FileEntry]](snapshot=self.snapshot_ref(), data=rows, page=page)

    def get_directory(self, path: str | None = None, *, limit: int | None = None,
                      offset: int | None = None) -> Envelope[DirectoryListing]:
        """One level of the tree below `path` ('' / None = repository root)."""
        limit, offset = limits.validate_page(limit, offset)
        listing, page = q_files.get_directory(self._db, self.scope, path, limit, offset)
        return Envelope[DirectoryListing](snapshot=self.snapshot_ref(), data=listing, page=page)

    def get_file(self, path: str) -> Envelope[FileDetail]:
        return Envelope[FileDetail](snapshot=self.snapshot_ref(), data=q_files.get_file(self._db, self.scope, path))

    # ---------------------------------------------------------------------------- R3: symbols

    def list_file_symbols(self, path: str, *, tree: bool = False) -> Envelope[SymbolOutline]:
        """Outline of a file, flat in source order or nested (`tree=True`), bounded by OUTLINE_MAX_SYMBOLS."""
        return Envelope[SymbolOutline](snapshot=self.snapshot_ref(),
                                       data=q_symbols.outline(self._db, self.scope, path, tree))

    def get_symbol(self, symbol_id: str, *, include: tuple[str, ...] | set[str] = ("children",)) -> Envelope[SymbolDetail]:
        return Envelope[SymbolDetail](
            snapshot=self.snapshot_ref(),
            data=q_symbols.get_symbol(self._db, self.scope, symbol_id, set(include)))

    def get_symbol_by_name(self, path: str, qualified_name: str, *, line: int | None = None,
                           definition_index: int | None = None) -> Envelope[SymbolMatches]:
        """
        Every definition of `qualified_name` in `path`. A qualified name is not unique (overloads, property
        setters, conditional redefinitions): when several exist, `ambiguous` is true and all are returned.
        """
        return Envelope[SymbolMatches](
            snapshot=self.snapshot_ref(),
            data=q_symbols.by_name(self._db, self.scope, path, qualified_name, line, definition_index))

    def search_symbols(self, q: str, *, mode: str = "auto", symbol_type: str | None = None,
                       language: str | None = None, path_prefix: str | None = None,
                       is_test: bool | None = None, limit: int | None = None,
                       offset: int | None = None) -> Envelope[list[SymbolBrief]]:
        limit, offset = limits.validate_page(limit, offset)
        rows, page = q_symbols.search(self._db, self.scope, q=q, mode=mode, symbol_type=symbol_type,
                                      language=language, path_prefix=path_prefix, is_test=is_test,
                                      limit=limit, offset=offset)
        return Envelope[list[SymbolBrief]](snapshot=self.snapshot_ref(), data=rows, page=page)

    # ---------------------------------------------------------------- R4: raw references

    def list_symbol_calls(self, symbol_id: str, *, limit: int | None = None,
                          offset: int | None = None) -> Envelope[list[RawCall]]:
        """Raw calls made inside one symbol. Not callees: see RawCall."""
        limit, offset = limits.validate_page(limit, offset)
        rows, page = q_references.symbol_calls(self._db, self.scope, symbol_id, limit, offset)
        return Envelope[list[RawCall]](snapshot=self.snapshot_ref(), data=rows, page=page)

    def list_file_calls(self, path: str, *, limit: int | None = None,
                        offset: int | None = None) -> Envelope[list[RawCall]]:
        limit, offset = limits.validate_page(limit, offset)
        rows, page = q_references.file_calls(self._db, self.scope, path, limit, offset)
        return Envelope[list[RawCall]](snapshot=self.snapshot_ref(), data=rows, page=page)

    def list_file_imports(self, path: str, *, limit: int | None = None,
                          offset: int | None = None) -> Envelope[list[RawImport]]:
        limit, offset = limits.validate_page(limit, offset)
        rows, page = q_references.file_imports(self._db, self.scope, path, limit, offset)
        return Envelope[list[RawImport]](snapshot=self.snapshot_ref(), data=rows, page=page)

    def find_call_sites_by_name(self, name: str, *, path_prefix: str | None = None, limit: int | None = None,
                                offset: int | None = None) -> Envelope[CallSiteSearch]:
        """Call sites whose called name equals `name`. NAME_ONLY: never claims to know who is called."""
        limit, offset = limits.validate_page(limit, offset)
        data, page = q_references.call_sites_by_name(self._db, self.scope, name, path_prefix, limit, offset)
        return Envelope[CallSiteSearch](snapshot=self.snapshot_ref(), data=data, page=page)

    # -------------------------------------------------------------------------- R5: source (from Git)

    def _reader(self) -> GitSourceReader:
        if self._reader_override is not None:
            return self._reader_override
        from app.services import git_workspace, partial_clone
        primary = GitSourceReader(git_workspace.repo_path(self._access.full_name))
        if partial_clone.mode() != "on-demand":
            return primary
        # Indexed on another machine (no clone here) or objects missing: the same read from a commit-pinned partial clone.
        return FetchingSourceReader(primary, lambda: partial_clone.store_for(self._db, self._access))

    def get_file_source(self, path: str, *, start_line: int | None = None,
                        end_line: int | None = None) -> Envelope[SourceSlice]:
        """Whole lines of a file at the indexed commit (line-granular). Reads Git, not the working directory."""
        data = q_source.file_source(self._db, self.scope, self._reader(), path, start_line, end_line)
        return Envelope[SourceSlice](snapshot=self.snapshot_ref(), data=data)

    def get_symbol_source(self, symbol_id: str, *, context_lines: int | None = None) -> Envelope[SymbolSource]:
        """The lines of one symbol (decorators included) with optional context. Line-granular, see SourceSlice."""
        data = q_source.symbol_source(self._db, self.scope, self._reader(), symbol_id, context_lines)
        return Envelope[SymbolSource](snapshot=self.snapshot_ref(), data=data)

    # ------------------------------------------------------------ R7: resolved relationships (from stored resolver results)

    def get_callers(self, symbol_id: str, *, status: str | None = None, is_test: bool | None = None,
                    path_prefix: str | None = None, limit: int | None = None,
                    offset: int | None = None) -> Envelope[CallersResult]:
        """Calls a resolver tied to this symbol with evidence (EXACT / INFERRED only), never by name."""
        limit, offset = limits.validate_page(limit, offset)
        data, page = q_resolution.callers(self._db, self.scope, symbol_id, status=status, is_test=is_test,
                                          path_prefix=path_prefix, limit=limit, offset=offset)
        return Envelope[CallersResult](snapshot=self.snapshot_ref(), data=data, page=page)

    def get_possible_callers(self, symbol_id: str, *, limit: int | None = None,
                             offset: int | None = None) -> Envelope[PossibleCallersResult]:
        """Ambiguous calls that list this symbol among their candidates. Not verified callers."""
        limit, offset = limits.validate_page(limit, offset)
        data, page = q_resolution.possible_callers(self._db, self.scope, symbol_id, limit, offset)
        return Envelope[PossibleCallersResult](snapshot=self.snapshot_ref(), data=data, page=page)

    def get_callees(self, symbol_id: str) -> Envelope[CalleesResult]:
        """What the calls made directly inside this symbol resolved to, with external / ambiguous / unresolved counted apart."""
        return Envelope[CalleesResult](snapshot=self.snapshot_ref(), data=q_resolution.callees(self._db, self.scope, symbol_id))

    def get_hierarchy(self, symbol_id: str) -> Envelope[HierarchyResult]:
        """Bases (linked, external, unresolved), subclasses, and override relationships of a class or method."""
        return Envelope[HierarchyResult](snapshot=self.snapshot_ref(), data=q_resolution.hierarchy(self._db, self.scope, symbol_id))

    def get_file_dependencies(self, path: str, *, limit: int | None = None,
                              offset: int | None = None) -> Envelope[FileDependenciesResult]:
        limit, offset = limits.validate_page(limit, offset)
        data, page = q_resolution.dependencies(self._db, self.scope, path, limit, offset)
        return Envelope[FileDependenciesResult](snapshot=self.snapshot_ref(), data=data, page=page)

    def get_file_dependents(self, path: str, *, limit: int | None = None,
                            offset: int | None = None) -> Envelope[FileDependentsResult]:
        limit, offset = limits.validate_page(limit, offset)
        data, page = q_resolution.dependents(self._db, self.scope, path, limit, offset)
        return Envelope[FileDependentsResult](snapshot=self.snapshot_ref(), data=data, page=page)

    def get_graph(self, level: str, *, focus: str | None = None, depth: int | None = None, direction: str | None = None,
                  kinds: str | list[str] | None = None, max_nodes: int | None = None) -> Envelope[GraphResult]:
        """Dependency graph at the folder, file or symbol level (see queries/graph.py). Edges are resolved references only."""
        depth, direction, kinds, max_nodes = q_graph.validate(level, depth, direction, kinds, max_nodes)
        if level == "folder":
            data = q_graph.folder_graph(self._db, self.scope, focus, kinds, max_nodes)
        elif level == "file":
            data = q_graph.file_graph(self._db, self.scope, focus, depth, direction, kinds, max_nodes)
        else:
            data = q_graph.symbol_graph(self._db, self.scope, focus, depth, direction, kinds, max_nodes)
        return Envelope[GraphResult](snapshot=self.snapshot_ref(), data=data)

    def get_call_evidence(self, call_id: str) -> Envelope[ReferenceEvidence]:
        return Envelope[ReferenceEvidence](snapshot=self.snapshot_ref(), data=q_resolution.call_evidence(self._db, self.scope, call_id))

    def get_import_evidence(self, import_id: str) -> Envelope[ReferenceEvidence]:
        return Envelope[ReferenceEvidence](snapshot=self.snapshot_ref(), data=q_resolution.import_evidence(self._db, self.scope, import_id))


    # ------------------------------------------------------------------ entities (HTML, CSS, SQL, cross-language)

    def list_entity_references(self, *, kind: str | None = None, status: str | None = None, reason: str | None = None, path: str | None = None,
                               source_symbol_id: str | None = None, target_symbol_id: str | None = None, limit: int | None = None,
                               offset: int | None = None) -> Envelope[list[EntityRef]]:
        """References of HTML / CSS / SQL / cross-language entities as stored, filterable by kind, status, reason, file and entity."""
        limit, offset = limits.validate_page(limit, offset)
        rows, page = q_entities.list_references(self._db, self.scope, kind=kind, status=status, reason=reason, path=path, source_symbol_id=source_symbol_id,
                                                target_symbol_id=target_symbol_id, limit=limit, offset=offset)
        return Envelope[list[EntityRef]](snapshot=self.snapshot_ref(), data=rows, page=page)

    def get_entity_reference_evidence(self, ref_id: str) -> Envelope[EntityRefEvidence]:
        return Envelope[EntityRefEvidence](snapshot=self.snapshot_ref(), data=q_entities.reference_evidence(self._db, self.scope, ref_id))

    def get_entity(self, symbol_id: str) -> Envelope[EntityDetail]:
        return Envelope[EntityDetail](snapshot=self.snapshot_ref(), data=q_entities.entity_detail(self._db, self.scope, symbol_id))

    def get_entity_relations(self, symbol_id: str) -> Envelope[EntityRelations]:
        return Envelope[EntityRelations](snapshot=self.snapshot_ref(), data=q_entities.entity_relations(self._db, self.scope, symbol_id))
