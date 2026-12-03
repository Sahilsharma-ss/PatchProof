"""
The naive baseline every resolver must beat: link a call to the symbol whose name equals the called name.
One candidate -> linked (EXACT, as a name-matcher would claim), several -> AMBIGUOUS, none -> UNRESOLVED.
It knows nothing about scopes, imports, builtins or receivers. Imports are not predicted.
"""
from __future__ import annotations

from .labels import Target
from .metrics import Prediction
from .raw import FixtureFacts, Site


def name_only(facts: FixtureFacts, site: Site) -> Prediction | None:
    if site.ref_kind != "call":
        return None
    name = site.called_name
    if not name or name == "<dynamic>":
        return Prediction("UNRESOLVED", reason="dynamic_callee")
    cands = tuple(Target(s.path, s.qualname, s.start_line) for s in facts.symbols if s.name == name)
    if len(cands) == 1:
        return Prediction("EXACT", target=cands[0])
    if len(cands) > 1:
        return Prediction("AMBIGUOUS", candidates=cands, reason="multiple_names")
    return Prediction("UNRESOLVED", reason="name_not_found")
