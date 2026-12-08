"""Class-hierarchy results of the JavaScript resolver: what each `extends` denotes, and which methods override which."""
from __future__ import annotations

from ..layer import LayerView
from ..outcomes import make_resolution
from ..types import BaseResolution, EvidenceBuilder, HierarchyResult, OverrideEdge
from .classes import ClassGraph


def resolve_hierarchy(view: LayerView, classes: ClassGraph, files=None) -> HierarchyResult:
    result = HierarchyResult()
    for cls in classes.classes():
        if files is not None and cls.file_id not in files:
            continue
        file = view.files[cls.file_id]
        for b in classes.bases(cls):
            b.ev.consulted(file.path, file.parse_status)
            result.bases.append(BaseResolution(cls.symbol_id, b.index, b.text, cls.start_line, "INHERITS",
                                               make_resolution(b.outcome, b.ev, links_files=False)))
        result.overrides.extend(_overrides(view, classes, cls))
    return result


def _overrides(view: LayerView, classes: ClassGraph, cls) -> list[OverrideEdge]:
    """
    Methods of `cls` that redefine a method of an ancestor, found inside the PROVEN part of the chain only (up to the
    first external or unresolved `extends`). A name match there is evidence of an override, not a guess by name.
    """
    ch = classes.chain(cls)
    out: list[OverrideEdge] = []
    for m in view.children.get(cls.symbol_id, ()):
        if m.type != "METHOD" or "constructor" in m.tags or "property" in m.tags:
            continue
        static = "static" in m.tags
        if len(classes.members(cls, m.name, static)) != 1:
            continue
        for anc in ch.classes[1:]:
            found = classes.members(anc, m.name, static)
            attrs = classes.attribute_owners(anc, m.name, static)
            if not found and not attrs:
                continue
            if len(found) == 1 and not attrs and "property" not in found[0].tags:
                f = view.files[anc.file_id]
                cf = view.files[cls.file_id]
                ev = (EvidenceBuilder("override")
                      .step("class", file=cf.path, name=cls.qualified_name, line=m.start_line)
                      .step("chain", **classes.describe(ch))
                      .step("overridden", cls=anc.qualified_name, name=m.name, line=found[0].start_line)
                      .consulted(cf.path, cf.parse_status).consulted(f.path, f.parse_status)
                      .target_key(f.path, found[0].qualified_name))
                status = "EXACT"
                if cf.parse_status != "PARSED" or f.parse_status != "PARSED":
                    ev.downgrade("partial_file")
                    status = "INFERRED"
                out.append(OverrideEdge(m.symbol_id, found[0].symbol_id, status, "override", ev.build(), m.start_line))
            break                                                  # the nearest ancestor that defines the name decides
    return out
