"""
Read-only retrieval endpoints. Thin on purpose: parse parameters, call RetrievalService, return its models.
Authorization, scoping, limits and consistency all live in app/retrieval; nothing here queries the database.
All paths are under /api/repositories/{repository_id} where repository_id is the GitHub repository id.
"""
from typing import Optional

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.authz import hook as authz_hook
from app.deps import current_user, get_db
from app.retrieval import RetrievalError, RetrievalService, authorize_repository, begin_read_transaction
from app.retrieval.schemas import (CalleesResult, CallersResult, FileDependenciesResult, FileDependentsResult,
                                   HierarchyResult, PossibleCallersResult, ReferenceEvidence, CallSiteSearch, DirectoryListing, Envelope, FileDetail, FileEntry,
                                   ParseProblem, RawCall, RawImport, RepositorySummary, ScanDetail, ScanSummary,
                                   SnapshotInfo, SourceSlice, SymbolBrief, SymbolDetail, SymbolMatches, SymbolOutline, SymbolSource)
from app.retrieval.schemas import EntityDetail, EntityRef, EntityRefEvidence, EntityRelations
from app.retrieval.graph_schemas import GraphResult
from database.models.user import User

router = APIRouter(prefix="/api/repositories/{repository_id}", tags=["Retrieval"])


def get_retrieval(repository_id: int, user: User = Depends(current_user),
                  db: Session = Depends(get_db)) -> RetrievalService:
    """Renew a stale link, then one REPEATABLE READ, READ ONLY transaction per request, then authorize inside it."""
    authz_hook.refresh_link(db, user.user_id, repository_id)
    begin_read_transaction(db)
    access = authorize_repository(db, user.user_id, repository_id)
    return RetrievalService(db, access)


async def retrieval_error_handler(request: Request, exc: RetrievalError) -> JSONResponse:
    return JSONResponse(status_code=exc.http_status, content=exc.to_dict())


def install_error_handlers(app) -> None:
    app.add_exception_handler(RetrievalError, retrieval_error_handler)


@router.get("/summary", response_model=Envelope[RepositorySummary])
def summary(svc: RetrievalService = Depends(get_retrieval)):
    return svc.get_repository_summary()


@router.get("/snapshot", response_model=Envelope[SnapshotInfo])
def snapshot(check_source: bool = Query(False), svc: RetrievalService = Depends(get_retrieval)):
    return svc.get_snapshot_info(check_source=check_source)


@router.get("/scans", response_model=Envelope[list[ScanSummary]])
def scans(limit: Optional[int] = Query(None), offset: Optional[int] = Query(None),
          status: Optional[str] = Query(None), svc: RetrievalService = Depends(get_retrieval)):
    return svc.list_scans(limit=limit, offset=offset, status=status)


@router.get("/scans/{scan_id}", response_model=Envelope[ScanDetail])
def scan_detail(scan_id: str, svc: RetrievalService = Depends(get_retrieval)):
    return svc.get_scan(scan_id)


@router.get("/parse-problems", response_model=Envelope[list[ParseProblem]])
def parse_problems(status: Optional[str] = Query(None), limit: Optional[int] = Query(None),
                   offset: Optional[int] = Query(None), svc: RetrievalService = Depends(get_retrieval)):
    return svc.list_parse_problems(status=status, limit=limit, offset=offset)


@router.get("/tree", response_model=Envelope[DirectoryListing])
def tree(path: Optional[str] = Query(None), limit: Optional[int] = Query(None),
         offset: Optional[int] = Query(None), svc: RetrievalService = Depends(get_retrieval)):
    return svc.get_directory(path, limit=limit, offset=offset)


@router.get("/files", response_model=Envelope[list[FileEntry]])
def files(path_prefix: Optional[str] = Query(None), language: Optional[str] = Query(None),
          parse_status: Optional[str] = Query(None), is_test: Optional[bool] = Query(None),
          q: Optional[str] = Query(None), limit: Optional[int] = Query(None),
          offset: Optional[int] = Query(None), svc: RetrievalService = Depends(get_retrieval)):
    return svc.list_files(path_prefix=path_prefix, language=language, parse_status=parse_status,
                          is_test=is_test, q=q, limit=limit, offset=offset)


@router.get("/file", response_model=Envelope[FileDetail])
def file_detail(path: str = Query(...), svc: RetrievalService = Depends(get_retrieval)):
    return svc.get_file(path)


@router.get("/file/symbols", response_model=Envelope[SymbolOutline])
def file_symbols(path: str = Query(...), tree: bool = Query(False), svc: RetrievalService = Depends(get_retrieval)):
    return svc.list_file_symbols(path, tree=tree)


@router.get("/symbols/search", response_model=Envelope[list[SymbolBrief]])
def symbols_search(q: str = Query(...), mode: str = Query("auto"), type: Optional[str] = Query(None),
                   language: Optional[str] = Query(None), path_prefix: Optional[str] = Query(None),
                   is_test: Optional[bool] = Query(None), limit: Optional[int] = Query(None),
                   offset: Optional[int] = Query(None), svc: RetrievalService = Depends(get_retrieval)):
    return svc.search_symbols(q, mode=mode, symbol_type=type, language=language, path_prefix=path_prefix,
                              is_test=is_test, limit=limit, offset=offset)


@router.get("/symbols/by-name", response_model=Envelope[SymbolMatches])
def symbol_by_name(path: str = Query(...), qualified_name: str = Query(...), line: Optional[int] = Query(None),
                   definition_index: Optional[int] = Query(None), svc: RetrievalService = Depends(get_retrieval)):
    return svc.get_symbol_by_name(path, qualified_name, line=line, definition_index=definition_index)


@router.get("/symbols/{symbol_id}", response_model=Envelope[SymbolDetail])
def symbol_detail(symbol_id: str, include: Optional[str] = Query("children"),
                  svc: RetrievalService = Depends(get_retrieval)):
    return svc.get_symbol(symbol_id, include={i for i in (include or "").split(",") if i})


@router.get("/file/calls", response_model=Envelope[list[RawCall]])
def file_calls(path: str = Query(...), limit: Optional[int] = Query(None), offset: Optional[int] = Query(None),
               svc: RetrievalService = Depends(get_retrieval)):
    return svc.list_file_calls(path, limit=limit, offset=offset)


@router.get("/file/imports", response_model=Envelope[list[RawImport]])
def file_imports(path: str = Query(...), limit: Optional[int] = Query(None), offset: Optional[int] = Query(None),
                 svc: RetrievalService = Depends(get_retrieval)):
    return svc.list_file_imports(path, limit=limit, offset=offset)


@router.get("/symbols/{symbol_id}/calls", response_model=Envelope[list[RawCall]])
def symbol_calls(symbol_id: str, limit: Optional[int] = Query(None), offset: Optional[int] = Query(None),
                 svc: RetrievalService = Depends(get_retrieval)):
    return svc.list_symbol_calls(symbol_id, limit=limit, offset=offset)


@router.get("/references/call-sites", response_model=Envelope[CallSiteSearch])
def call_sites(name: str = Query(...), path_prefix: Optional[str] = Query(None), limit: Optional[int] = Query(None),
               offset: Optional[int] = Query(None), svc: RetrievalService = Depends(get_retrieval)):
    return svc.find_call_sites_by_name(name, path_prefix=path_prefix, limit=limit, offset=offset)


@router.get("/file/source", response_model=Envelope[SourceSlice])
def file_source(path: str = Query(...), start_line: Optional[int] = Query(None),
                end_line: Optional[int] = Query(None), svc: RetrievalService = Depends(get_retrieval)):
    return svc.get_file_source(path, start_line=start_line, end_line=end_line)


@router.get("/symbols/{symbol_id}/source", response_model=Envelope[SymbolSource])
def symbol_source(symbol_id: str, context_lines: Optional[int] = Query(None),
                  svc: RetrievalService = Depends(get_retrieval)):
    return svc.get_symbol_source(symbol_id, context_lines=context_lines)


# ----------------------------------------------------------------------------------------- R7: resolved relationships

@router.get("/symbols/{symbol_id}/callers", response_model=Envelope[CallersResult])
def symbol_callers(symbol_id: str, status: Optional[str] = Query(None), is_test: Optional[bool] = Query(None),
                   path_prefix: Optional[str] = Query(None), limit: Optional[int] = Query(None),
                   offset: Optional[int] = Query(None), svc: RetrievalService = Depends(get_retrieval)):
    return svc.get_callers(symbol_id, status=status, is_test=is_test, path_prefix=path_prefix, limit=limit, offset=offset)


@router.get("/symbols/{symbol_id}/possible-callers", response_model=Envelope[PossibleCallersResult])
def symbol_possible_callers(symbol_id: str, limit: Optional[int] = Query(None), offset: Optional[int] = Query(None),
                            svc: RetrievalService = Depends(get_retrieval)):
    return svc.get_possible_callers(symbol_id, limit=limit, offset=offset)


@router.get("/symbols/{symbol_id}/callees", response_model=Envelope[CalleesResult])
def symbol_callees(symbol_id: str, svc: RetrievalService = Depends(get_retrieval)):
    return svc.get_callees(symbol_id)


@router.get("/symbols/{symbol_id}/hierarchy", response_model=Envelope[HierarchyResult])
def symbol_hierarchy(symbol_id: str, svc: RetrievalService = Depends(get_retrieval)):
    return svc.get_hierarchy(symbol_id)


@router.get("/file/dependencies", response_model=Envelope[FileDependenciesResult])
def file_dependencies(path: str = Query(...), limit: Optional[int] = Query(None), offset: Optional[int] = Query(None),
                      svc: RetrievalService = Depends(get_retrieval)):
    return svc.get_file_dependencies(path, limit=limit, offset=offset)


@router.get("/file/dependents", response_model=Envelope[FileDependentsResult])
def file_dependents(path: str = Query(...), limit: Optional[int] = Query(None), offset: Optional[int] = Query(None),
                    svc: RetrievalService = Depends(get_retrieval)):
    return svc.get_file_dependents(path, limit=limit, offset=offset)


@router.get("/graph", response_model=Envelope[GraphResult])
def dependency_graph(level: str = Query("file"), focus: Optional[str] = Query(None), depth: Optional[int] = Query(None),
                     direction: Optional[str] = Query(None), kinds: Optional[str] = Query(None),
                     max_nodes: Optional[int] = Query(None), svc: RetrievalService = Depends(get_retrieval)):
    """level=folder|file|symbol; focus = folder path, file path or symbol id; kinds = comma list of import,call,inherit,reference."""
    return svc.get_graph(level, focus=focus, depth=depth, direction=direction, kinds=kinds, max_nodes=max_nodes)


@router.get("/references/calls/{call_id}/evidence", response_model=Envelope[ReferenceEvidence])
def call_evidence(call_id: str, svc: RetrievalService = Depends(get_retrieval)):
    return svc.get_call_evidence(call_id)


@router.get("/references/imports/{import_id}/evidence", response_model=Envelope[ReferenceEvidence])
def import_evidence(import_id: str, svc: RetrievalService = Depends(get_retrieval)):
    return svc.get_import_evidence(import_id)


# ---------------------------------------------------------------------------- entities (HTML, CSS, SQL, cross-language; docs/17)

@router.get("/entity-references", response_model=Envelope[list[EntityRef]])
def entity_references(kind: Optional[str] = Query(None), status: Optional[str] = Query(None), reason: Optional[str] = Query(None),
                      path: Optional[str] = Query(None), source_symbol_id: Optional[str] = Query(None), target_symbol_id: Optional[str] = Query(None),
                      limit: Optional[int] = Query(None), offset: Optional[int] = Query(None), svc: RetrievalService = Depends(get_retrieval)):
    return svc.list_entity_references(kind=kind, status=status, reason=reason, path=path, source_symbol_id=source_symbol_id,
                                      target_symbol_id=target_symbol_id, limit=limit, offset=offset)


@router.get("/entity-references/{ref_id}/evidence", response_model=Envelope[EntityRefEvidence])
def entity_reference_evidence(ref_id: str, svc: RetrievalService = Depends(get_retrieval)):
    return svc.get_entity_reference_evidence(ref_id)


@router.get("/entities/{symbol_id}", response_model=Envelope[EntityDetail])
def entity(symbol_id: str, svc: RetrievalService = Depends(get_retrieval)):
    return svc.get_entity(symbol_id)


@router.get("/entities/{symbol_id}/relations", response_model=Envelope[EntityRelations])
def entity_relations(symbol_id: str, svc: RetrievalService = Depends(get_retrieval)):
    return svc.get_entity_relations(symbol_id)
