"""TypeScript hierarchy: `extends` of classes and interfaces (INHERITS), `implements` (IMPLEMENTS), overrides."""
from __future__ import annotations

from ..javascript.hierarchy import resolve_hierarchy as js_hierarchy
from ..layer import LayerView
from ..outcomes import make_resolution
from ..types import BaseResolution, EvidenceBuilder, HierarchyResult


def resolve_hierarchy(view: LayerView, calls, files=None) -> HierarchyResult:
    result = js_hierarchy(view, calls.classes, files)                         # classes: extends + overrides
    ordered = sorted((s for s in view.symbols.values() if s.type in ("CLASS", "INTERFACE")),
                     key=lambda s: (view.path_of(s.file_id), s.start_line, s.qualified_name))
    for sym in ordered:
        if files is not None and sym.file_id not in files:
            continue
        f = view.files[sym.file_id]
        parent = view.symbols.get(sym.parent_id) if sym.parent_id else None
        if sym.type == "INTERFACE":                                           # `interface A extends B, C`
            for i, text in enumerate(sym.base_classes):
                ev = EvidenceBuilder("base").step("base", file=f.path, cls=sym.qualified_name, text=text, line=sym.start_line)
                ev.consulted(f.path, f.parse_status)
                out = calls._expression_outcome(text, f, parent, ev)
                result.bases.append(BaseResolution(sym.symbol_id, i, text, sym.start_line, "INHERITS", make_resolution(out, ev, links_files=False)))
        first = len(sym.base_classes)
        for j, text in enumerate(sym.extra.get("interfaces") or ()):          # `class C implements I, J`
            ev = EvidenceBuilder("base").step("implements", file=f.path, cls=sym.qualified_name, text=text, line=sym.start_line)
            ev.consulted(f.path, f.parse_status)
            out = calls._expression_outcome(text, f, parent, ev)
            result.bases.append(BaseResolution(sym.symbol_id, first + j, text, sym.start_line, "IMPLEMENTS", make_resolution(out, ev, links_files=False)))
    return result
