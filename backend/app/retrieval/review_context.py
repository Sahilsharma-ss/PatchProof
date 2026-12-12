"""
Review context for one pull request: everything the knowledge base knows that is relevant to reviewing it, in ONE call.

    pr = PullRequestRetrieval(db, access, 42)
    bundle = build_review_context(pr)          # PrEnvelope[ReviewContext]

It is a pure composition of read-only `PullRequestRetrieval` methods (changed files, changed symbols, effective relationships,
symbol source, impact). It writes nothing, adds no query of its own and no access path: authorization and the stale / pin checks
happen when the `PullRequestRetrieval` is constructed, exactly as for every other pull request endpoint.

Honesty rules (same as the rest of the retrieval layer):
  * `callers` are only the resolved ones (EXACT / INFERRED) that the resolver stored; nothing is guessed by name.
  * Every cut by a budget is reported (`truncated`, `omitted_*`); nothing is dropped silently.
  * A failure to read one symbol's source or relationships is reported on that symbol (`source_error`,
    `relationships_error`) and does not fail the whole bundle.
  * Calls the resolver could not resolve are not listed as callees, but they are counted (`unresolved_callees`).
  * Impact is `impact_available` only when the latest run COMPLETED. A RUNNING or FAILED run is reported by
    `impact_status` and its nodes are not listed, so a missing analysis never reads as "nothing is affected".
  * `changed_test_files` lists test files THIS pull request changed. Finding existing tests that cover a symbol is not done here.

Optional extensions (all off by default, so the bundle above is unchanged for existing callers; the review agents turn them on):
  * `base=`: the MAIN `RetrievalService` read IN THE SAME TRANSACTION as `pr`. Because constructing `pr` proved that the layer's
    base generation is MAIN's current one, MAIN is then exactly the pull request's base, and each CONTRACT_CHANGED /
    BODY_CHANGED / REMOVED symbol gets its base ("before") source next to the PR ("after") source.
  * `include_changed_references=True`: MAIN references that resolve differently under the pull request are attached to the
    changed symbol they used to point to (or now point to): the callers a contract change or a removal may have broken.
  * `order="risk"`: symbols are chosen for the budget by risk (CONTRACT_CHANGED, REMOVED, BODY_CHANGED, ADDED, file-level).
  * `deadline=`: a `time.monotonic()` value; symbols not reached by then are omitted and counted in `omitted_for_time`.
"""
from __future__ import annotations

import time
from typing import Optional

from .errors import InvalidArgument, RetrievalError
from .pr_schemas import ChangedFile, ChangedSymbol, EffectiveCall, ImpactNodeOut, OverriddenReference, PrEnvelope
from .schemas import SymbolRef, _Model

# Budgets: the defaults keep a bundle small enough for an agent's prompt; callers may lower them, never raise past the caps.
DEFAULT_MAX_SYMBOLS = 20
DEFAULT_MAX_CALLERS = 20
DEFAULT_MAX_CALLEES = 20
DEFAULT_MAX_IMPACT_NODES = 50
DEFAULT_SOURCE_CONTEXT_LINES = 0
CAP_MAX_SYMBOLS = 50
CAP_MAX_CALLERS = 100
CAP_MAX_CALLEES = 100
CAP_MAX_IMPACT_NODES = 200
CAP_CHANGED_FILES = 200
CAP_CHANGED_SYMBOLS = 200

CAP_CHANGED_REFERENCES = 200                       # one page of overridden references (the retrieval page maximum)
DEFAULT_MAX_CHANGED_REFERENCES = 20                # attached per symbol

# Changes whose symbol exists in the pull request layer and so can be asked for relationships and source.
_LIVE_CHANGES = ("ADDED", "CONTRACT_CHANGED", "BODY_CHANGED")
# Changes whose symbol exists in MAIN (the base) and so has a "before" version.
_BASE_CHANGES = ("CONTRACT_CHANGED", "BODY_CHANGED", "REMOVED")
# order="risk": a changed contract or a removal can break callers the pull request did not touch.
_RISK = {"CONTRACT_CHANGED": 0, "REMOVED": 1, "BODY_CHANGED": 2, "ADDED": 3}
ORDERS = ("default", "risk")

# The only impact run status whose nodes are a finished analysis (impact_runs_status_check: RUNNING | COMPLETED | FAILED).
_IMPACT_COMPLETED = "COMPLETED"


class ReviewCaller(_Model):
    caller: Optional[SymbolRef] = None
    line: Optional[int] = None
    callee_expr: str
    resolution: str                                # EXACT | INFERRED (only resolved calls are listed)
    overridden: bool = False                       # the result comes from the pull request, not from MAIN's stored row


class ReviewCallee(_Model):
    target: Optional[SymbolRef] = None
    callee_expr: str
    resolution: str


class ReviewSymbol(_Model):
    symbol_id: Optional[str] = None
    base_symbol_id: Optional[str] = None
    qualified_name: Optional[str] = None
    symbol_type: Optional[str] = None
    path: str
    change: str
    source: Optional[str] = None
    source_start_line: Optional[int] = None
    source_end_line: Optional[int] = None
    source_truncated: bool = False
    source_error: Optional[str] = None             # stable error code when the source could not be read
    relationships_error: Optional[str] = None      # stable error code when callers / callees could not be read
    callers: list[ReviewCaller] = []
    callees: list[ReviewCallee] = []
    omitted_callers: int = 0
    omitted_callees: int = 0                       # resolved callees cut by the budget
    unresolved_callees: int = 0                    # calls out the resolver could not resolve (not listed, not a budget cut)
    relationships_truncated: bool = False
    # extensions (filled only when requested, see the module docstring)
    base_source: Optional[str] = None              # the symbol as it is in MAIN (the pull request's base)
    base_source_start_line: Optional[int] = None
    base_source_end_line: Optional[int] = None
    base_source_truncated: bool = False
    base_source_error: Optional[str] = None
    changed_references: list[OverriddenReference] = []   # MAIN references to / from this symbol that resolve differently now
    omitted_changed_references: int = 0


class ReviewContext(_Model):
    pr_number: int
    changed_files: list[ChangedFile]
    changed_files_total: int
    changed_test_files: list[str]
    symbols: list[ReviewSymbol]
    symbols_total: int                             # changed symbols read (a lower bound when `truncated` and the page was cut)
    omitted_symbols: int                           # changed symbols with no entry in `symbols` because of the budget
    impact_nodes: list[ImpactNodeOut]
    impact_total: Optional[int] = None
    impact_available: bool                         # True only for a COMPLETED run
    impact_status: Optional[str] = None            # RUNNING | COMPLETED | FAILED; None when no run exists or impact was not asked for
    truncated: bool                                # ANY budget cut something
    # extensions
    omitted_for_time: int = 0                      # symbols not looked up because the deadline passed (included in omitted_symbols)
    changed_references_total: Optional[int] = None # overridden references read (None when not requested)
    unattached_changed_references: list[OverriddenReference] = []   # changed references not tied to a listed symbol (capped)


def _clamp(value: int | None, default: int, cap: int, name: str) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidArgument(f"{name} must be an integer.")
    if value < 0:
        raise InvalidArgument(f"{name} must not be negative.")
    return min(value, cap)


def _caller(c: EffectiveCall) -> ReviewCaller:
    return ReviewCaller(caller=c.caller, line=c.line, callee_expr=c.callee_expr, resolution=c.resolution, overridden=c.overridden)


def _callee(c: EffectiveCall) -> ReviewCallee:
    return ReviewCallee(target=c.target, callee_expr=c.callee_expr, resolution=c.resolution)


def _review_symbol(pr, cs: ChangedSymbol, *, max_callers: int, max_callees: int, include_source: bool,
                   context_lines: int, base=None) -> ReviewSymbol:
    out = ReviewSymbol(symbol_id=cs.symbol_id, base_symbol_id=cs.base_symbol_id, qualified_name=cs.qualified_name,
                       symbol_type=cs.symbol_type, path=cs.path, change=cs.change)
    if base is not None and include_source and cs.base_symbol_id and cs.change in _BASE_CHANGES:
        try:
            src = base.get_symbol_source(cs.base_symbol_id, context_lines=context_lines).data
            out.base_source, out.base_source_start_line, out.base_source_end_line = src.text, src.start_line, src.end_line
            out.base_source_truncated = bool(src.truncated)
        except RetrievalError as e:
            out.base_source_error = e.code
    if cs.symbol_id is None or cs.change not in _LIVE_CHANGES:
        return out                                 # removed / file-level entries have nothing to look up in the layer
    try:
        rel = pr.get_effective_relationships(cs.symbol_id).data
        out.callers = [_caller(c) for c in rel.callers[:max_callers]]
        out.omitted_callers = max(0, len(rel.callers) - max_callers)
        resolved = [c for c in rel.calls_out if c.target is not None]
        out.callees = [_callee(c) for c in resolved[:max_callees]]
        out.omitted_callees = max(0, len(resolved) - max_callees)
        out.unresolved_callees = len(rel.calls_out) - len(resolved)
        out.relationships_truncated = bool(rel.truncated)
    except RetrievalError as e:
        out.relationships_error = e.code
    if include_source:
        try:
            src = pr.get_symbol_source(cs.symbol_id, context_lines=context_lines).data
            out.source, out.source_start_line, out.source_end_line = src.text, src.start_line, src.end_line
            out.source_truncated = bool(src.truncated)
        except RetrievalError as e:
            out.source_error = e.code
    return out


def _attach_changed_references(symbols: list[ReviewSymbol], refs: list[OverriddenReference], per_symbol: int) -> list[OverriddenReference]:
    """A reference belongs to the listed symbol it used to resolve to (base side) or now resolves to (PR side)."""
    by_base = {s.base_symbol_id: s for s in symbols if s.base_symbol_id}
    by_head = {s.symbol_id: s for s in symbols if s.symbol_id}
    unattached = []
    for r in refs:
        owner = (by_base.get(r.base_target.symbol_id) if r.base_target else None) or (by_head.get(r.target.symbol_id) if r.target else None)
        if owner is None:
            unattached.append(r)
        elif len(owner.changed_references) < per_symbol:
            owner.changed_references.append(r)
        else:
            owner.omitted_changed_references += 1
    return unattached


def build_review_context(pr, *, max_symbols: int | None = None, max_callers: int | None = None, max_callees: int | None = None,
                         max_impact_nodes: int | None = None, include_source: bool = True,
                         context_lines: int = DEFAULT_SOURCE_CONTEXT_LINES, base=None, include_changed_references: bool = False,
                         max_changed_references: int | None = None, order: str = "default",
                         deadline: float | None = None) -> PrEnvelope[ReviewContext]:
    """One bundle for the pull request `pr` (a `PullRequestRetrieval`). Read-only; see the module docstring.

    Raises InvalidArgument for a budget that is not a non-negative integer (budgets above their cap are lowered to it)."""
    max_symbols = _clamp(max_symbols, DEFAULT_MAX_SYMBOLS, CAP_MAX_SYMBOLS, "max_symbols")
    max_callers = _clamp(max_callers, DEFAULT_MAX_CALLERS, CAP_MAX_CALLERS, "max_callers")
    max_callees = _clamp(max_callees, DEFAULT_MAX_CALLEES, CAP_MAX_CALLEES, "max_callees")
    max_impact_nodes = _clamp(max_impact_nodes, DEFAULT_MAX_IMPACT_NODES, CAP_MAX_IMPACT_NODES, "max_impact_nodes")
    max_changed_references = _clamp(max_changed_references, DEFAULT_MAX_CHANGED_REFERENCES, CAP_CHANGED_REFERENCES,
                                    "max_changed_references")
    if order not in ORDERS:
        raise InvalidArgument(f"order must be one of {', '.join(ORDERS)}.")

    files_env = pr.list_changed_files(limit=CAP_CHANGED_FILES)
    files = list(files_env.data)
    files_more = bool(files_env.page and files_env.page.has_more)
    files_total = files_env.page.total if files_env.page and files_env.page.total is not None else len(files)

    syms_env = pr.list_changed_symbols(limit=CAP_CHANGED_SYMBOLS)
    changed = list(syms_env.data)
    syms_more = bool(syms_env.page and syms_env.page.has_more)
    symbols_total = syms_env.page.total if syms_env.page and syms_env.page.total is not None else len(changed)

    # Entries that can be looked up come first, so the budget is spent on them and not on file-level markers.
    if order == "risk":
        changed.sort(key=lambda s: (_RISK.get(s.change, 9), s.path, s.start_line or 0))
    else:
        changed.sort(key=lambda s: (s.change not in _LIVE_CHANGES, s.path, s.start_line or 0))
    chosen = changed[:max_symbols]
    symbols, omitted_for_time = [], 0
    for cs in chosen:
        if deadline is not None and time.monotonic() >= deadline:
            omitted_for_time = len(chosen) - len(symbols)
            break
        symbols.append(_review_symbol(pr, cs, max_callers=max_callers, max_callees=max_callees, include_source=include_source,
                                      context_lines=context_lines, base=base))
    omitted_symbols = max(0, symbols_total - len(symbols))

    changed_refs_total, unattached, refs_more = None, [], False
    if include_changed_references:
        refs_env = pr.list_overridden_references(limit=CAP_CHANGED_REFERENCES)
        refs = list(refs_env.data)
        refs_more = bool(refs_env.page and refs_env.page.has_more)
        changed_refs_total = len(refs)
        unattached = _attach_changed_references(symbols, refs, max_changed_references)

    run_impact = pr.get_impact(limit=max_impact_nodes).data if max_impact_nodes else None
    impact_status = run_impact.run.status if run_impact is not None else None
    impact = run_impact if impact_status == _IMPACT_COMPLETED else None   # an unfinished or failed run is not evidence
    impact_nodes = list(impact.nodes) if impact is not None else []
    impact_total = impact.run.node_count if impact is not None else None

    truncated = (omitted_symbols > 0 or files_more or syms_more or files_total > len(files) or refs_more
                 or any(s.omitted_callers or s.omitted_callees or s.relationships_truncated or s.source_truncated
                        or s.base_source_truncated or s.omitted_changed_references for s in symbols)
                 or (impact is not None and (impact.run.truncated or (impact_total or 0) > len(impact_nodes))))

    data = ReviewContext(pr_number=pr.scope.pr_number, changed_files=files, changed_files_total=files_total,
                         changed_test_files=sorted(f.path for f in files if f.is_test and f.change != "DELETED"),
                         symbols=symbols, symbols_total=symbols_total, omitted_symbols=omitted_symbols,
                         impact_nodes=impact_nodes, impact_total=impact_total, impact_available=impact is not None,
                         impact_status=impact_status, truncated=bool(truncated), omitted_for_time=omitted_for_time,
                         changed_references_total=changed_refs_total,
                         unattached_changed_references=unattached[:max_changed_references])
    return PrEnvelope[ReviewContext](snapshot=pr.snapshot_ref(), data=data)
