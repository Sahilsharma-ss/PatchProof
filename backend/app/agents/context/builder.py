"""
L1: the initial context of a review, built once per review by the orchestrator and shared by every agent.

It is a composition of the retrieval layer (no SQL of its own): `review_context.build_review_context` with the review extensions
on (before/after source, changed references, risk order, deadline), plus the layer summary, all read in ONE pinned
transaction so the whole bundle describes one consistent version. Two additions from the same read, because the L4 traces
showed agents spending their first turns on them: the PR's file tree (paths only, so files are found instead of guessed) and
the source of unchanged direct callers of changed symbols (where a changed contract usually breaks). Rendering into prompt
text, under a token budget, is `render.py`; agents that want more than the budget allowed fetch it with tools (L2).

Two more additions, both cheap and both to save turns:
  * the author's intent (title, description, branches, commit messages) from GitHub (`pr_metadata`), read outside the pinned
    transaction; it is untrusted text and is rendered inside the same untrusted block as the code. Failure never stops a review:
    `intent_error` says why it is missing.
  * a caller too long to show whole still shows its calling lines (`call_site_*`), so a changed contract can be checked against
    the actual call without a tool round trip.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

from app.retrieval import RetrievalError
from app.retrieval.pr_metadata import PrMetadata, PrMetadataResult
from app.retrieval.pr_schemas import PrSummary
from app.retrieval.review_context import ReviewContext, build_review_context

from .budget import ContextBudget
from .pinned import PinnedPr, Pins


CALLER_CHANGES = ("CONTRACT_CHANGED", "BODY_CHANGED", "ADDED")
CALL_SITE_LINES = 2              # lines shown before and after a calling line
MAX_CALL_SITE_SPAN = 20          # calling lines further apart than this: only the first one is shown

logger = logging.getLogger(__name__)


@dataclass
class CallerSource:
    """An unchanged direct caller of a changed symbol, with its PR-version source (identical to base: it is unchanged)."""
    symbol_id: str
    qualified_name: str
    path: str
    start_line: int
    end_line: int
    text: Optional[str]                      # None: too long or unavailable (then `skipped` says why)
    calls: list[str] = field(default_factory=list)   # the changed symbols it calls
    skipped: Optional[str] = None
    whole_file: bool = False                         # text is the whole file (small and unchanged), not just the caller
    also: list[str] = field(default_factory=list)    # other callers in that file, shown with it
    call_lines: list[int] = field(default_factory=list)   # lines where it calls a changed symbol (PR version)
    call_site_text: Optional[str] = None             # those lines with CALL_SITE_LINES around them, when `text` is None (TOO_LONG)
    call_site_start: Optional[int] = None


@dataclass
class InitialContext:
    pins: Pins
    repository: str
    summary: PrSummary
    bundle: ReviewContext
    budget: ContextBudget
    build_ms: int
    text: str = ""                            # rendered (render.py)
    tokens_estimate: int = 0
    rendered_symbols: int = 0                 # symbols that made it into the text with their source
    compacted_symbols: list[str] = field(default_factory=list)   # in the text without source (budget)
    dropped_symbols: list[str] = field(default_factory=list)     # not in the text at all (budget)
    source_shown: Optional[list[int]] = None  # indexes into bundle.symbols whose source is in the text; None: not rendered
    files: list = field(default_factory=list)         # FileEntry of the PR's view, by path (at most budget.max_files)
    files_more: bool = False                          # the tree has more files than listed
    callers: list[CallerSource] = field(default_factory=list)
    callers_shown: Optional[list[int]] = None         # indexes into `callers` whose source is in the text
    call_sites_shown: Optional[list[int]] = None      # indexes into `callers` whose calling lines (only) are in the text
    intent: Optional[PrMetadata] = None               # title, description, commits from GitHub (untrusted author text)
    intent_error: Optional[str] = None                # NO_INSTALLATION | GITHUB_NOT_FOUND | GITHUB_UNAVAILABLE | NOT_REQUESTED

    def stats(self) -> dict:
        b = self.bundle
        return {
            "tokens_estimate": self.tokens_estimate, "max_tokens": self.budget.max_tokens, "build_ms": self.build_ms,
            "changed_files": b.changed_files_total, "symbols_total": b.symbols_total, "symbols_looked_up": len(b.symbols),
            "symbols_rendered_with_source": self.rendered_symbols, "symbols_compacted": len(self.compacted_symbols),
            "symbols_dropped": len(self.dropped_symbols), "omitted_for_time": b.omitted_for_time,
            "source_errors": sorted({e for s in b.symbols for e in (s.source_error, s.base_source_error) if e}),
            "relationship_errors": sorted({s.relationships_error for s in b.symbols if s.relationships_error}),
            "changed_references": b.changed_references_total, "impact_status": b.impact_status, "impact_total": b.impact_total,
            "truncated": b.truncated or bool(self.compacted_symbols or self.dropped_symbols),
            "files_listed": len(self.files), "files_more": self.files_more,
            "caller_sources": sum(1 for c in self.callers if c.text is not None),
            "caller_sources_rendered": len(self.callers_shown or []),
            "call_sites_rendered": len(self.call_sites_shown or []),
            "intent": self.intent is not None, "intent_error": self.intent_error,
        }


IntentFetcher = Callable[[PinnedPr], PrMetadataResult]


def github_intent(pinned: PinnedPr) -> PrMetadataResult:
    """The default fetcher: the pull request's title, description and commits from GitHub (repo-scoped installation token)."""
    from app.retrieval.pr_metadata import fetch_pr_metadata
    with pinned._sf() as db:
        return fetch_pr_metadata(db, pinned.access, pinned.pins.pr_number, layer_head_sha=pinned.pins.head_sha)


def build_initial_context(pinned: PinnedPr, budget: Optional[ContextBudget] = None, *, render: bool = True,
                          intent: Optional[IntentFetcher] = github_intent) -> InitialContext:
    budget = budget or ContextBudget.from_env()
    meta = _fetch_intent(pinned, intent)              # network: outside the pinned transaction
    started = time.monotonic()
    with pinned.read() as view:
        summary = view.pr.get_summary().data
        bundle = build_review_context(
            view.pr, base=view.base, order="risk", include_changed_references=True,
            max_symbols=budget.max_symbols, max_callers=budget.max_callers, max_callees=budget.max_callees,
            max_impact_nodes=budget.max_impact_nodes, max_changed_references=budget.max_changed_references,
            deadline=started + budget.seconds).data
        files, more = _files(view, budget)
        callers = _caller_sources(view, bundle, budget, deadline=started + budget.seconds)
    ctx = InitialContext(pins=pinned.pins, repository=pinned.access.full_name, summary=summary, bundle=bundle, budget=budget,
                         build_ms=int((time.monotonic() - started) * 1000), files=files, files_more=more, callers=callers,
                         intent=meta.metadata, intent_error=meta.error)
    if render:
        from .render import render_context
        render_context(ctx)
    return ctx


def _fetch_intent(pinned: PinnedPr, fetcher: Optional[IntentFetcher]) -> PrMetadataResult:
    """The intent never stops a review: anything going wrong is reported as missing intent."""
    if fetcher is None:
        return PrMetadataResult(error="NOT_REQUESTED")
    try:
        return fetcher(pinned)
    except Exception as e:                           # noqa: BLE001 - a convenience, never a reason to fail a review
        logger.warning("intent of PR #%s not read: %s", getattr(getattr(pinned, "pins", None), "pr_number", "?"), type(e).__name__)
        return PrMetadataResult(error="GITHUB_UNAVAILABLE")


def _files(view, budget: ContextBudget) -> tuple[list, bool]:
    if budget.max_files <= 0:
        return [], False
    try:
        env = view.pr.list_files(limit=min(budget.max_files, 200))
    except RetrievalError:                    # the tree is a convenience: without it the agent still has list_files
        return [], False
    return list(env.data), bool(env.page and env.page.has_more)


def _caller_sources(view, bundle, budget: ContextBudget, *, deadline: float) -> list[CallerSource]:
    """Direct callers (resolved, PR view) of changed symbols that are not changed themselves, highest-risk symbol first."""
    changed = {s.symbol_id for s in bundle.symbols if s.symbol_id}
    picked: dict[str, CallerSource] = {}
    for s in bundle.symbols:
        if s.change not in CALLER_CHANGES or not s.symbol_id:
            continue
        for c in s.callers:
            ref = c.caller
            if ref is None or ref.symbol_id in changed:
                continue
            if ref.symbol_id in picked:
                if s.qualified_name and s.qualified_name not in picked[ref.symbol_id].calls:
                    picked[ref.symbol_id].calls.append(s.qualified_name)
                if c.line is not None and c.line not in picked[ref.symbol_id].call_lines:
                    picked[ref.symbol_id].call_lines.append(c.line)
                continue
            if len(picked) >= budget.max_caller_sources:
                break
            picked[ref.symbol_id] = CallerSource(ref.symbol_id, ref.qualified_name, ref.file_path, ref.start_line,
                                                 ref.start_line, None, [s.qualified_name] if s.qualified_name else [],
                                                 call_lines=[c.line] if c.line is not None else [])
    changed_paths = {f.path for f in bundle.changed_files}
    whole: dict[str, CallerSource] = {}                 # path -> the block that shows the whole (small, unchanged) file
    for cs in picked.values():
        if time.monotonic() > deadline:
            cs.skipped = "TIME_BUDGET"
            continue
        if cs.path in whole:                            # another caller in the same file: already shown with it
            cs.skipped, cs.start_line = "SAME_FILE", whole[cs.path].start_line
            whole[cs.path].also.append(cs.qualified_name)
            continue
        try:
            src = view.pr.get_symbol_source(cs.symbol_id, context_lines=0).data
            if cs.path not in changed_paths:            # a small unchanged file: all of it (imports included) costs little
                f = view.pr.get_file_source(cs.path, start_line=1, end_line=budget.max_caller_lines).data
                if f.total_lines and f.total_lines <= budget.max_caller_lines and not f.truncated:
                    src, cs.whole_file = f, True
                    whole[cs.path] = cs
        except RetrievalError as e:
            cs.skipped = e.code
            continue
        cs.start_line, cs.end_line = src.start_line, src.end_line
        if src.end_line - src.start_line + 1 > budget.max_caller_lines or src.truncated:
            cs.skipped = "TOO_LONG"
            _read_call_site(view, cs)
            continue
        cs.text = src.text
    return list(picked.values())


def _read_call_site(view, cs: CallerSource) -> None:
    """The calling lines of a caller too long to show whole, with CALL_SITE_LINES around them (one block, PR version)."""
    lines = sorted(cs.call_lines)
    if not lines:
        return
    last = lines[-1] if lines[-1] - lines[0] <= MAX_CALL_SITE_SPAN else lines[0]
    try:
        src = view.pr.get_file_source(cs.path, start_line=max(1, lines[0] - CALL_SITE_LINES), end_line=last + CALL_SITE_LINES).data
    except RetrievalError:
        return                                        # the caller stays listed by name, as before
    if src.end_line >= src.start_line and src.text:
        cs.call_site_text, cs.call_site_start = src.text, src.start_line
