"""
Adapter: any registered language resolver's results as benchmark predictions. Language-independent: the resolver
is found through the registry by the descriptor's file languages, and the Resolution -> Prediction mapping only
uses the shared Resolution type.
"""
from __future__ import annotations

from app.resolution.registry import resolvers_for
from app.resolution.types import Resolution

from .labels import Target
from .metrics import Prediction
from .raw import FixtureFacts, Site


def _target(view, file_id, symbol_id) -> Target:
    if symbol_id is not None:
        s = view.symbols[symbol_id]
        return Target(view.path_of(s.file_id), s.qualified_name, s.start_line)
    return Target(view.path_of(file_id), None)


def to_prediction(view, r: Resolution) -> Prediction:
    if r.status in ("EXACT", "INFERRED"):
        return Prediction(r.status, target=_target(view, r.target_file_id, r.target_symbol_id))
    if r.status == "AMBIGUOUS":
        cands = tuple(_target(view, c.file_id, c.symbol_id) for c in r.candidates)
        return Prediction("AMBIGUOUS", candidates=cands, reason=r.reason)
    if r.status == "EXTERNAL":
        return Prediction("EXTERNAL", origin=(r.evidence.get("external") or {}).get("origin"))
    return Prediction("UNRESOLVED", reason=r.reason)


def resolver_predictor(facts: FixtureFacts, site: Site) -> Prediction | None:
    """The registered resolver's verdict for this site; None for kinds the resolver does not handle yet."""
    results = facts.cache.get("results")
    if results is None:
        classes = resolvers_for(facts.language.file_languages)
        if not classes:
            raise LookupError(f"no resolver is registered for {facts.language.file_languages}")
        resolver = classes[0](facts.view)
        hierarchy = resolver.resolve_hierarchy() if classes[0].handles_hierarchy else None
        results = {"IMPORT": resolver.resolve_imports(),
                   "CALL": resolver.resolve_calls() if classes[0].handles_calls else {},
                   "BASE": {(b.class_symbol_id, b.index): b.resolution for b in hierarchy.bases} if hierarchy else {}}
        facts.cache["results"] = results
    if site.ref_kind == "import":
        r = results["IMPORT"].get(facts.import_ids[site.id])
    elif site.ref_kind == "base":
        r = results["BASE"].get(facts.base_ids[site.id])
    else:
        r = results["CALL"].get(facts.call_ids[site.id])
    return None if r is None else to_prediction(facts.view, r)
