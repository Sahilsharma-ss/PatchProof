"""Class-hierarchy results of the Python resolver: what each base denotes, and which methods override which."""
from __future__ import annotations

from ..layer import LayerView
from ..types import BaseResolution, EvidenceBuilder, HierarchyResult, OverrideEdge
from .classes import PROPERTY_DECORATORS, ClassGraph, _dec_name
from ..outcomes import make_resolution

def _mangled(name: str) -> bool:
    return name.startswith("__") and not name.endswith("__")


def _is_property(sym) -> bool:
    return bool({_dec_name(d) for d in sym.decorators} & PROPERTY_DECORATORS)


def resolve_hierarchy(view: LayerView, classes: ClassGraph, files=None) -> HierarchyResult:
    result = HierarchyResult()
    for cls in classes.classes():
        if files is not None and cls.file_id not in files:
            continue
        file = view.files[cls.file_id]
        for b in classes.bases(cls):
            ev = b.ev
            ev.consulted(file.path, file.parse_status)
            resolution = make_resolution(b.outcome, ev, links_files=False)
            result.bases.append(BaseResolution(cls.symbol_id, b.index, b.text, cls.start_line, "INHERITS", resolution))
        result.overrides.extend(_overrides(view, classes, cls))
    return result


def _overrides(view: LayerView, classes: ClassGraph, cls) -> list[OverrideEdge]:
    """
    Methods of `cls` that redefine a method of an ancestor. A name match counts only INSIDE the proven part of the
    MRO (up to the first external or unknown node): it is evidence of an override there, not a guess by name.
    """
    mro = classes.mro(cls)
    out: list[OverrideEdge] = []
    for m in view.children.get(cls.symbol_id, ()):
        if m.type != "METHOD" or _mangled(m.name) or _is_property(m) or len(classes.defs(cls, m.name)) != 1:
            continue
        for node in mro.nodes[1:]:
            if node.kind != "class":
                break                                              # past this point the MRO is not proven
            anc = view.symbols[node.symbol_id]
            found = classes.defs(anc, m.name)
            if not found:
                continue
            if len(found) == 1 and found[0].type == "METHOD" and not _is_property(found[0]):
                f = view.files[anc.file_id]
                ev = (EvidenceBuilder("override")
                      .step("class", file=view.path_of(cls.file_id), name=cls.qualified_name, line=m.start_line)
                      .step("mro", **classes.describe(mro))
                      .step("overridden", cls=anc.qualified_name, name=m.name, line=found[0].start_line)
                      .consulted(view.path_of(cls.file_id), view.files[cls.file_id].parse_status)
                      .consulted(f.path, f.parse_status)
                      .target_key(f.path, found[0].qualified_name))
                status = "INFERRED" if (view.files[cls.file_id].parse_status != "PARSED" or f.parse_status != "PARSED") else "EXACT"
                if status == "INFERRED":
                    ev.downgrade("partial_file")
                out.append(OverrideEdge(m.symbol_id, found[0].symbol_id, status, "override", ev.build(), m.start_line))
            break                                                  # the nearest ancestor that defines the name decides
    return out
