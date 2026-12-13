"""
Pull request layer endpoints (read-only). Thin, like the MAIN retrieval routes: parse parameters, call `PullRequestRetrieval`.

    /api/repositories/{repository_id}/pulls                         list the pull request layers and their state
    /api/repositories/{repository_id}/pulls/{n}/status              the state of one layer (also for a stale or building one)
    /api/repositories/{repository_id}/pulls/{n}/review-status       the AI review job (queued / running / last) and current pins
    POST /api/repositories/{repository_id}/pulls/{n}/reviews        OWNER: queue a manual AI review (idempotent; docs/33 Stage 6)
    /api/repositories/{repository_id}/pulls/{n}/intent              title, description, commits from GitHub (also before a layer exists)
    /api/repositories/{repository_id}/pulls/{n}                     metadata: pins, file counts, override counts, impact run
    /api/repositories/{repository_id}/pulls/{n}/changes/files       files added / modified / deleted
    /api/repositories/{repository_id}/pulls/{n}/changes/symbols     declaration-level delta against MAIN
    /api/repositories/{repository_id}/pulls/{n}/overrides           MAIN references that resolve differently under the PR
    /api/repositories/{repository_id}/pulls/{n}/symbols/{id}/relationships   effective calls and edges of one symbol
    /api/repositories/{repository_id}/pulls/{n}/impact              impact analysis (nodes of the latest run)
    /api/repositories/{repository_id}/pulls/{n}/{tree,files,file,file/symbols,file/source,symbols/search,symbols/{id},symbols/{id}/source}
                                                                    the effective view, same parameters as the MAIN endpoints

Every endpoint except the list and `status` refuses a layer that is not READY or was built against an older MAIN (409
STALE_OVERLAY), and honours the pins `?head_sha=` (40 hex) and `?base_generation=` (409 PIN_MISMATCH when they differ).
Authorization is the repository's: a user who may not read the repository gets the same 404 as for an unknown one.
"""
from typing import Optional

from fastapi import APIRouter, Body, Depends, Path, Query
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.authz import hook as authz_hook
from app.deps import current_user, get_db
from app.retrieval import RepoAccess, RetrievalError, authorize_repository, begin_read_transaction
from app.retrieval.pr_metadata import PrMetadataResult, fetch_pr_metadata
from app.retrieval.pr_schemas import (ChangedFile, ChangedSymbol, EffectiveRelationships, OverlayStatus, OverriddenReference, PrEnvelope,
                                      PrImpact, PrListEntry, PrSummary)
from app.retrieval.pr_service import PullRequestRetrieval, get_overlay_status, list_pull_requests
from app.retrieval.schemas import (DirectoryListing, Envelope, FileDetail, FileEntry, PageInfo, SourceSlice, SymbolBrief, SymbolDetail,
                                   SymbolOutline, SymbolSource)
from database.models.user import User

router = APIRouter(prefix="/api/repositories/{repository_id}/pulls", tags=["Pull requests"])

_SHA = r"^[0-9a-fA-F]{40}$"


def get_access(repository_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> RepoAccess:
    """Renew a stale link, then one REPEATABLE READ, READ ONLY transaction per request, then authorize inside it."""
    authz_hook.refresh_link(db, user.user_id, repository_id)
    begin_read_transaction(db)
    return authorize_repository(db, user.user_id, repository_id)


def get_pr(pr_number: int, head_sha: Optional[str] = Query(None, pattern=_SHA, description="refuse unless the layer is at this head commit"),
           base_generation: Optional[int] = Query(None, ge=0, description="refuse unless the layer was built against this MAIN generation"),
           access: RepoAccess = Depends(get_access), db: Session = Depends(get_db)) -> PullRequestRetrieval:
    return PullRequestRetrieval(db, access, pr_number, head_sha=head_sha, base_generation=base_generation)


@router.get("", response_model=dict)
def pulls(limit: Optional[int] = Query(None), offset: Optional[int] = Query(None), access: RepoAccess = Depends(get_access),
          db: Session = Depends(get_db)):
    rows, page = list_pull_requests(db, access, limit=limit, offset=offset)
    return {"data": [r.model_dump(mode="json") for r in rows], "page": page.model_dump(mode="json")}


@router.get("/{pr_number}/status", response_model=OverlayStatus)
def status(pr_number: int, access: RepoAccess = Depends(get_access), db: Session = Depends(get_db)):
    return get_overlay_status(db, access, pr_number)


@router.get("/{pr_number}/review-status", response_model=dict)
def review_status(pr_number: int, access: RepoAccess = Depends(get_access), db: Session = Depends(get_db)):
    from app.agents.orchestration import manual
    return manual.review_status(db, access, pr_number)


def _request_review(user_id, repository_id: int, pr_number: int, rerun: bool):
    """Runs in a worker thread with its own session: a link refresh and, for an older PR, a GitHub check may touch the network."""
    from app.agents.orchestration import manual
    from app.retrieval import NotFound
    from database.connection import SessionLocal
    with SessionLocal() as db:
        authz_hook.refresh_link(db, user_id, repository_id)
        try:
            access = authorize_repository(db, user_id, repository_id)
        except NotFound:
            return 404, {"detail": "Repository not found.", "code": "NOT_FOUND"}
        try:
            return 202, manual.request_review(db, access, pr_number, rerun=rerun)
        except manual.ReviewRequestRefused as e:
            db.rollback()
            return e.status, e.to_dict()


@router.post("/{pr_number}/reviews", status_code=202)
async def request_review(repository_id: int, pr_number: int, rerun: bool = Body(False, embed=True), user: User = Depends(current_user)):
    """
    Queue a manual AI review of the pull request's current layer (OWNER only). Repeated requests, and a request that meets an
    automatic one, give the same job. `rerun` reviews a commit that already has a finished review again (manual recovery,
    also after the automatic attempts are exhausted). An older pull request without a recorded state is verified on GitHub.
    """
    status_code, body = await run_in_threadpool(_request_review, user.user_id, repository_id, pr_number, rerun)
    return JSONResponse(status_code=status_code, content=body)


@router.get("/{pr_number}/intent", response_model=PrMetadataResult)
def intent(pr_number: int = Path(..., gt=0, le=2 ** 31 - 1), access: RepoAccess = Depends(get_access), db: Session = Depends(get_db)):
    """What the author says the PR does (title, description, commits), read live from GitHub; `error` when it cannot be.

    Answers in every layer state (like `status`): it reads GitHub, not the layer. `head_matches_layer` compares GitHub's head
    with the analysed one. The text is the author's: clients must show it as plain text, never as HTML."""
    try:
        layer_head = get_overlay_status(db, access, pr_number).head_sha
    except RetrievalError:
        layer_head = None                         # no layer yet: the intent is still readable
    return fetch_pr_metadata(db, access, pr_number, layer_head_sha=layer_head)


@router.get("/{pr_number}", response_model=PrEnvelope[PrSummary])
def summary(pr: PullRequestRetrieval = Depends(get_pr)):
    return pr.get_summary()


@router.get("/{pr_number}/changes/files", response_model=PrEnvelope[list[ChangedFile]])
def changed_files(limit: Optional[int] = Query(None), offset: Optional[int] = Query(None), pr: PullRequestRetrieval = Depends(get_pr)):
    return pr.list_changed_files(limit=limit, offset=offset)


@router.get("/{pr_number}/changes/symbols", response_model=PrEnvelope[list[ChangedSymbol]])
def changed_symbols(path: Optional[str] = Query(None), limit: Optional[int] = Query(None), offset: Optional[int] = Query(None),
                    pr: PullRequestRetrieval = Depends(get_pr)):
    return pr.list_changed_symbols(path=path, limit=limit, offset=offset)


@router.get("/{pr_number}/overrides", response_model=PrEnvelope[list[OverriddenReference]])
def overrides(limit: Optional[int] = Query(None), offset: Optional[int] = Query(None), pr: PullRequestRetrieval = Depends(get_pr)):
    return pr.list_overridden_references(limit=limit, offset=offset)


@router.get("/{pr_number}/symbols/{symbol_id}/relationships", response_model=PrEnvelope[EffectiveRelationships])
def relationships(symbol_id: str, pr: PullRequestRetrieval = Depends(get_pr)):
    return pr.get_effective_relationships(symbol_id)


@router.get("/{pr_number}/impact", response_model=PrEnvelope[Optional[PrImpact]])
def impact(state: Optional[str] = Query(None, pattern="^(UNCERTAIN|IMPACTED)$"), channel: Optional[str] = Query(None, pattern="^(CONTRACT|BEHAVIOR)$"),
           limit: Optional[int] = Query(None), offset: Optional[int] = Query(None), pr: PullRequestRetrieval = Depends(get_pr)):
    return pr.get_impact(state=state, channel=channel, limit=limit, offset=offset)


# ------------------------------------------------------------------------------------------ the effective view

@router.get("/{pr_number}/tree", response_model=PrEnvelope[DirectoryListing])
def tree(path: Optional[str] = Query(None), limit: Optional[int] = Query(None), offset: Optional[int] = Query(None),
         pr: PullRequestRetrieval = Depends(get_pr)):
    return pr.get_directory(path, limit=limit, offset=offset)


@router.get("/{pr_number}/files", response_model=PrEnvelope[list[FileEntry]])
def files(path_prefix: Optional[str] = Query(None), language: Optional[str] = Query(None), parse_status: Optional[str] = Query(None),
          is_test: Optional[bool] = Query(None), q: Optional[str] = Query(None), limit: Optional[int] = Query(None),
          offset: Optional[int] = Query(None), pr: PullRequestRetrieval = Depends(get_pr)):
    return pr.list_files(path_prefix=path_prefix, language=language, parse_status=parse_status, is_test=is_test, q=q, limit=limit, offset=offset)


@router.get("/{pr_number}/file", response_model=PrEnvelope[FileDetail])
def file_detail(path: str = Query(...), pr: PullRequestRetrieval = Depends(get_pr)):
    return pr.get_file(path)


@router.get("/{pr_number}/file/symbols", response_model=PrEnvelope[SymbolOutline])
def file_symbols(path: str = Query(...), tree: bool = Query(False), pr: PullRequestRetrieval = Depends(get_pr)):
    return pr.list_file_symbols(path, tree=tree)


@router.get("/{pr_number}/file/source", response_model=PrEnvelope[SourceSlice])
def file_source(path: str = Query(...), start_line: Optional[int] = Query(None), end_line: Optional[int] = Query(None),
                pr: PullRequestRetrieval = Depends(get_pr)):
    return pr.get_file_source(path, start_line=start_line, end_line=end_line)


@router.get("/{pr_number}/symbols/search", response_model=PrEnvelope[list[SymbolBrief]])
def symbols_search(q: str = Query(...), mode: str = Query("auto"), type: Optional[str] = Query(None), language: Optional[str] = Query(None),
                   path_prefix: Optional[str] = Query(None), is_test: Optional[bool] = Query(None), limit: Optional[int] = Query(None),
                   offset: Optional[int] = Query(None), pr: PullRequestRetrieval = Depends(get_pr)):
    return pr.search_symbols(q, mode=mode, symbol_type=type, language=language, path_prefix=path_prefix, is_test=is_test, limit=limit, offset=offset)


@router.get("/{pr_number}/symbols/{symbol_id}", response_model=PrEnvelope[SymbolDetail])
def symbol_detail(symbol_id: str, include: Optional[str] = Query("children"), pr: PullRequestRetrieval = Depends(get_pr)):
    return pr.get_symbol(symbol_id, include={i for i in (include or "").split(",") if i})


@router.get("/{pr_number}/symbols/{symbol_id}/source", response_model=PrEnvelope[SymbolSource])
def symbol_source(symbol_id: str, context_lines: Optional[int] = Query(None), pr: PullRequestRetrieval = Depends(get_pr)):
    return pr.get_symbol_source(symbol_id, context_lines=context_lines)
