"""
Resolution of the CSS reference kinds (design doc 17, section 4).

  CSS_IMPORT / CSS_URL / CSS_FONT_SRC / CSS_COMPOSES   a path, resolved from the STYLESHEET's own location (the document's for
                                                         an embedded block): repository file, EXTERNAL, or UNRESOLVED
  CSS_VAR_USE            the `--name` definitions that can supply it
  CSS_ANIMATION_NAME     the @keyframes of that name
  CSS_FONT_FAMILY_USE    the @font-face blocks of that family

Definitions are looked up among the files VISIBLE to the using file (graph.py). The cascade is only decided where it can be:

  * one definition                                   EXACT when it is unconditional and in the file's own import chain,
                                                     INFERRED when it comes from a sibling sheet of a document that loads this one
                                                     (`cascade_scope_assumed`) or sits inside @media/@supports/@container/@scope
                                                     (`conditional_definition`) or this stylesheet has no known consumer
  * several definitions in ONE file, all unconditional, same selectors, same layer
                                                     INFERRED to the winner (important, then layer, then source order):
                                                     `cascade_winner`
  * anything else (different selectors, files, media) AMBIGUOUS `competing_definitions`, candidates listed: which one applies depends
                                                     on the element, the document or the viewport, and no unique value is claimed
  * none                                             UNRESOLVED `definition_not_found` (a script may set it; a fallback value is noted)

`var()` through a font-family name that no @font-face defines is EXTERNAL (system or externally loaded font).
"""
from __future__ import annotations

import uuid
from typing import Optional

from ..layer import FileFacts, LayerView, ReferenceFacts, SymbolFacts
from ..outcomes import Outcome, make_resolution
from ..types import Candidate, EvidenceBuilder, Resolution
from .graph import WebGraph
from .html_refs import lookup_outcome
from .model import HtmlDoc, attrs_of
from .urls import UrlIndex


class CssRefs:
    KINDS = frozenset({"CSS_IMPORT", "CSS_URL", "CSS_FONT_SRC", "CSS_COMPOSES", "CSS_VAR_USE", "CSS_ANIMATION_NAME",
                       "CSS_FONT_FAMILY_USE"})
    PATH_KINDS = frozenset({"CSS_IMPORT", "CSS_URL", "CSS_FONT_SRC", "CSS_COMPOSES"})

    def __init__(self, view: LayerView, urls: UrlIndex, docs: dict[uuid.UUID, HtmlDoc], graph: WebGraph):
        self.view, self.urls, self.docs, self.graph = view, urls, docs, graph

    def resolve(self, r: ReferenceFacts) -> Resolution:
        f = self.view.files[r.file_id]
        ev = EvidenceBuilder("css")
        ev.consulted(f.path, f.parse_status)
        if r.dynamic:
            ev.step("dynamic", value=r.name[:120] or None, why=r.extra.get("reason"))
            return make_resolution(Outcome("UNRESOLVED", "dynamic_value", reason="dynamic_value"), ev)
        if r.kind in self.PATH_KINDS:
            return self.path(r, f, ev)
        if r.kind == "CSS_VAR_USE":
            return self.definition(r, f, ev, self.graph.customs, r.name, "custom property")
        if r.kind == "CSS_ANIMATION_NAME":
            return self.definition(r, f, ev, self.graph.keyframes, r.name, "keyframes")
        return self.font_family(r, f, ev)

    # ------------------------------------------------------------------ paths
    def path(self, r: ReferenceFacts, f: FileFacts, ev: EvidenceBuilder) -> Resolution:
        doc = self.docs.get(f.file_id)
        lk = self.urls.lookup(r.name, f, doc.base_href if doc else None)
        o = lookup_outcome(lk, ev, r.name, f)
        if o.kind == "LINK":
            target = lk.files[0]
            if r.kind == "CSS_IMPORT":
                if target.language != "css":
                    ev.caveat("target_is_not_css")
                elif self.graph.reaches(target.file_id, f.file_id):
                    ev.caveat("import_cycle")
                for k in ("layer", "supports", "media"):
                    if r.extra.get(k) not in (None, ""):
                        ev.detail(**{k: str(r.extra[k])[:80]})
            elif r.kind == "CSS_COMPOSES":
                if target.language != "css":
                    ev.caveat("target_is_not_css")
                ev.detail(classes=",".join(r.extra.get("classes") or [])[:100] or None)
            elif r.kind == "CSS_FONT_SRC" and target.language != "asset":
                ev.caveat("target_is_not_a_font_file")
        return make_resolution(o, ev)

    # ------------------------------------------------------------------ definitions
    def definition(self, r, f, ev, index, name: str, label: str) -> Resolution:
        visible = self.graph.visible(f.file_id)
        declared = self.graph.declared_scope(f.file_id) | {f.file_id}
        for fid in sorted(visible, key=lambda x: self.view.path_of(x)):
            ev.consulted(self.view.path_of(fid), self.view.file(fid).parse_status)
        defs = [d for d in index.get(name, ()) if d.file_id in visible]
        ev.step("lookup", what=label, name=name[:80], visible_files=len(visible), definitions=len(defs))
        if not self.graph.consumers_known(f.file_id):
            ev.caveat("no_known_consumer_document")
        if not defs:
            if r.extra.get("has_fallback"):
                ev.caveat("fallback_present")
            registered = [d for d in index.get(name, ()) if False]
            ev.caveat("may_be_set_at_run_time")
            return make_resolution(Outcome("UNRESOLVED", "no_definition", reason="definition_not_found"), ev)
        if len(defs) == 1:
            d = defs[0]
            self._qualify(d, declared, ev, f)
            return make_resolution(Outcome("LINK", "single_definition", symbol_id=d.symbol_id, member_kind="symbol"), ev)
        winner = self._cascade_winner(defs)
        if winner is not None:
            ev.step("cascade", winner_line=winner.start_line, among=len(defs))
            ev.downgrade("cascade_winner")
            self._qualify(winner, declared, ev, f)
            return make_resolution(Outcome("LINK", "cascade_winner", symbol_id=winner.symbol_id, member_kind="symbol"), ev)
        ev.step("competing", definitions=len(defs))
        return make_resolution(Outcome("AMBIGUOUS", "competing_definitions", reason="competing_definitions",
                                       candidates=[Candidate(symbol_id=d.symbol_id, reason=f"line {d.start_line}")
                                                   for d in sorted(defs, key=lambda s: (self.view.path_of(s.file_id), s.start_line))]),
                               ev)

    def _qualify(self, d: SymbolFacts, declared: set[uuid.UUID], ev: EvidenceBuilder, f: FileFacts) -> None:
        a = attrs_of(d)
        if a.get("conditions"):
            ev.downgrade("conditional_definition")
            ev.detail(conditions=[c.get("type") for c in a["conditions"]][:4])
        if d.file_id not in declared:
            ev.downgrade("cascade_scope_assumed")
        elif not self.graph.consumers_known(f.file_id) and d.file_id != f.file_id and False:
            ev.downgrade("no_known_consumer_document")
        if not self.graph.consumers_known(f.file_id) and f.language == "css":
            ev.downgrade("no_known_consumer_document")

    def _cascade_winner(self, defs: list[SymbolFacts]) -> Optional[SymbolFacts]:
        """The definition that wins, when the cascade can be decided from the stylesheet alone; else None."""
        files = {d.file_id for d in defs}
        if len(files) != 1:
            return None
        attrs = [attrs_of(d) for d in defs]
        if any(a.get("conditions") for a in attrs):
            return None
        if len({tuple(a.get("selectors") or ()) for a in attrs}) != 1 or len({a.get("layer") for a in attrs}) != 1:
            return None
        if any(a.get("registered") for a in attrs):
            return None
        return max(zip(defs, attrs), key=lambda p: (bool(p[1].get("important")), p[1].get("order", 0)))[0]

    # ------------------------------------------------------------------ fonts
    def font_family(self, r, f, ev) -> Resolution:
        visible = self.graph.visible(f.file_id)
        for fid in sorted(visible, key=lambda x: self.view.path_of(x)):
            ev.consulted(self.view.path_of(fid), self.view.file(fid).parse_status)
        faces = [d for d in self.graph.faces.get(r.name.lower(), ()) if d.file_id in visible]
        ev.step("lookup", what="font family", name=r.name[:80], visible_files=len(visible), definitions=len(faces))
        if not faces:
            return make_resolution(Outcome("EXTERNAL", "undeclared_family",
                                           external={"origin": "system_or_external_font", "family": r.name[:80]}), ev)
        if len(faces) == 1:
            self._qualify(faces[0], self.graph.declared_scope(f.file_id) | {f.file_id}, ev, f)
            return make_resolution(Outcome("LINK", "font_face", symbol_id=faces[0].symbol_id, member_kind="symbol"), ev)
        ev.step("faces", count=len(faces))
        return make_resolution(Outcome("AMBIGUOUS", "font_faces", reason="multiple_providers", candidates=[
            Candidate(symbol_id=d.symbol_id, reason=str(attrs_of(d).get("font_weight") or attrs_of(d).get("font_style") or ""))
            for d in sorted(faces, key=lambda s: (self.view.path_of(s.file_id), s.start_line))]), ev)
