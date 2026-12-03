"""Adapter: the Python resolver's results as benchmark predictions. Imports only in R2."""
from __future__ import annotations

from app.resolution.python.resolver import PythonResolver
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


def python_resolver(facts: FixtureFacts, site: Site) -> Prediction | None:
    if site.ref_kind != "import":
        return None                               # calls arrive with R3
    resolver = facts.cache.get("python")
    if resolver is None:
        resolver = facts.cache["python"] = PythonResolver(facts.view)
        facts.cache["imports"] = resolver.resolve_imports()
    return to_prediction(facts.view, facts.cache["imports"][facts.import_ids[site.id]])
