"""
L1: the initial context of a review, built once per review by the orchestrator and shared by every agent.

It is a composition of the retrieval layer (no SQL of its own): `review_context.build_review_context` with the review extensions
on (before/after source, changed references, risk order, deadline), plus the layer summary, all read in ONE pinned
transaction so the whole bundle describes one consistent version. Rendering into prompt text, under a token budget, is
`render.py`; agents that want more than the budget allowed fetch it with tools (L2).
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Optional

from app.retrieval.pr_schemas import PrSummary
from app.retrieval.review_context import ReviewContext, build_review_context

from .budget import ContextBudget
from .pinned import PinnedPr, Pins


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
        }


def build_initial_context(pinned: PinnedPr, budget: Optional[ContextBudget] = None, *, render: bool = True) -> InitialContext:
    budget = budget or ContextBudget.from_env()
    started = time.monotonic()
    with pinned.read() as view:
        summary = view.pr.get_summary().data
        bundle = build_review_context(
            view.pr, base=view.base, order="risk", include_changed_references=True,
            max_symbols=budget.max_symbols, max_callers=budget.max_callers, max_callees=budget.max_callees,
            max_impact_nodes=budget.max_impact_nodes, max_changed_references=budget.max_changed_references,
            deadline=started + budget.seconds).data
    ctx = InitialContext(pins=pinned.pins, repository=pinned.access.full_name, summary=summary, bundle=bundle, budget=budget,
                         build_ms=int((time.monotonic() - started) * 1000))
    if render:
        from .render import render_context
        render_context(ctx)
    return ctx
