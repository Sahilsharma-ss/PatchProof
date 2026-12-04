"""Java hierarchy: `extends` (INHERITS), `implements` (IMPLEMENTS) and method overrides (OVERRIDES)."""
from __future__ import annotations

from typing import Optional

from ..layer import LayerView, SymbolFacts
from ..outcomes import Outcome, make_resolution
from ..types import BaseResolution, Candidate, EvidenceBuilder, HierarchyResult, OverrideEdge
from .engine import Ctx, Engine, JType, TYPE_KINDS
from .names import origin_of


def _outcome(t: JType) -> Outcome:
    if t.kind == "CLASS":
        return Outcome("LINK", "supertype", file_id=t.symbol.file_id, symbol_id=t.symbol.symbol_id, member_kind="symbol")
    if t.kind == "EXTERNAL":
        return Outcome("EXTERNAL", "external_supertype", external={"module": t.fqn, "origin": origin_of(t.fqn), "qualname": t.fqn, "is_module": False})
    if t.kind == "AMBIGUOUS":
        return Outcome("AMBIGUOUS", "supertype", reason="multiple_providers", candidates=[Candidate(symbol_id=s.symbol_id) for s in t.candidates])
    return Outcome("UNRESOLVED", "supertype", reason=t.name if t.kind == "UNKNOWN" and t.name and t.name != "unknown" else "name_not_found")


def resolve_hierarchy(view: LayerView, engine: Engine, files=None) -> HierarchyResult:
    result = HierarchyResult()
    ordered = sorted((s for s in view.symbols.values() if s.type in TYPE_KINDS),
                     key=lambda s: (view.path_of(s.file_id), s.start_line, s.qualified_name))
    for cls in ordered:
        if files is not None and cls.file_id not in files:
            continue
        f = view.files[cls.file_id]
        texts = [*cls.base_classes, *(cls.extra.get("interfaces") or ())]
        supers = engine.supertypes(cls)
        for i, (text, (rel, t)) in enumerate(zip(texts, supers)):
            ev = EvidenceBuilder("base").step("base", file=f.path, cls=cls.qualified_name, text=text, line=cls.start_line, relation=rel)
            ev.consulted(f.path, f.parse_status)
            if t.kind == "CLASS":
                ev.target_key(view.path_of(t.symbol.file_id), t.symbol.qualified_name)
            relation = "IMPLEMENTS" if rel == "implements" else "INHERITS"
            result.bases.append(BaseResolution(cls.symbol_id, i, text, cls.start_line, relation, make_resolution(_outcome(t), ev, links_files=False)))
        result.overrides.extend(_overrides(view, engine, cls))
    return result


def _norm(engine: Engine, m, ctx: Ctx) -> tuple:
    from .typeref import parse_type
    out = []
    for p in m.params:
        t = engine.of_text(p, Ctx(engine.file_of(m.owner), m.symbol, m.owner))
        out.append((t.kind, t.fqn or (t.symbol.symbol_id if t.symbol else t.name), t.dims))
    return tuple(out)


def _overrides(view: LayerView, engine: Engine, cls: SymbolFacts) -> list[OverrideEdge]:
    """A method redefines the nearest same-signature, non-private, non-static method of a supertype in the repository."""
    out: list[OverrideEdge] = []
    ancestors, _, _ = engine.ancestors(cls)
    if not ancestors:
        return out
    cf = view.files[cls.file_id]
    for m in engine.methods_of(cls):
        s = m.symbol
        if "constructor" in s.tags or m.static or "private" in (s.extra.get("modifiers") or ()):
            continue
        sig = _norm(engine, m, None)
        for anc in ancestors:
            hit = next((o for o in engine.methods_of(anc) if o.symbol.name == s.name and not o.static and "constructor" not in o.symbol.tags
                        and "private" not in (o.symbol.extra.get("modifiers") or ()) and o.arity == m.arity and _norm(engine, o, None) == sig), None)
            if hit is None:
                continue
            af = view.files[anc.file_id]
            ev = (EvidenceBuilder("override")
                  .step("class", file=cf.path, name=cls.qualified_name, line=s.start_line)
                  .step("overridden", cls=anc.qualified_name, name=s.name, line=hit.symbol.start_line)
                  .consulted(cf.path, cf.parse_status).consulted(af.path, af.parse_status)
                  .target_key(af.path, hit.symbol.qualified_name))
            status = "EXACT"
            if cf.parse_status != "PARSED" or af.parse_status != "PARSED":
                ev.downgrade("partial_file")
                status = "INFERRED"
            out.append(OverrideEdge(s.symbol_id, hit.symbol.symbol_id, status, "override", ev.build(), s.start_line))
            break                                              # the nearest ancestor that declares it decides
    return out
