"""WebResolver: HTML and CSS references and the selector -> element edges. One resolver for both languages because an HTML
document and its stylesheets are one view: a `<link>` connects them, an `@import` chains them, and a selector is matched against
the elements of the documents that load its stylesheet."""
from __future__ import annotations

import uuid
from typing import Optional

from ..base import LanguageResolver
from ..layer import LayerView
from ..reference_kinds import kinds_of
from ..types import DerivedEdge, EdgeResult, EvidenceBuilder, Resolution
from .css_refs import CssRefs
from .graph import WebGraph
from .html_refs import HtmlRefs
from .model import attrs_of, build_docs
from .selectors import MAYBE, NO, UNSUPPORTED, YES, Matcher
from .urls import UrlIndex

RESOLVER_VERSION = 1
MAX_EDGES_PER_SELECTOR = 50


class WebResolver(LanguageResolver):
    name = "web"
    languages = ("html", "css")
    version = RESOLVER_VERSION
    handles_imports = False
    handles_references = True
    reference_kinds = kinds_of("web")
    handles_edges = True
    edge_types = ("STYLES",)
    index_all_files = True              # a reference may name any file: scripts, images, fonts

    def __init__(self, view: LayerView):
        super().__init__(view)
        self.urls = UrlIndex(view)
        self.docs = build_docs(view)
        self.graph = WebGraph(view, self.urls, self.docs)
        self.html = HtmlRefs(view, self.urls, self.docs)
        self.css = CssRefs(view, self.urls, self.docs, self.graph)
        self._matchers: dict[uuid.UUID, Matcher] = {}

    def resolve_imports(self, files: Optional[set[uuid.UUID]] = None) -> dict:
        return {}

    def resolve_references(self, files: Optional[set[uuid.UUID]] = None) -> dict[uuid.UUID, Resolution]:
        out: dict[uuid.UUID, Resolution] = {}
        for ref in self.view.references.values():
            if files is not None and ref.file_id not in files:
                continue
            if ref.kind in HtmlRefs.KINDS:
                out[ref.ref_id] = self.html.resolve(ref)
            elif ref.kind in CssRefs.KINDS:
                out[ref.ref_id] = self.css.resolve(ref)
        return out

    # ------------------------------------------------------------------ what a file's results can depend on without naming it
    def implicit_dependencies(self) -> dict[uuid.UUID, set[uuid.UUID]]:
        """A stylesheet's results depend on the documents that load it and on everything those documents load (definitions are
        looked up there, selectors are matched against their elements); a document's on the sheets it loads."""
        out: dict[uuid.UUID, set[uuid.UUID]] = {}
        for fid in self.graph.files:
            vis = self.graph.visible(fid) - {fid}
            if fid not in self.docs:
                vis |= set(self.graph.consumers.get(fid, ()))
            if vis:
                out[fid] = set(vis)
        return out

    # ------------------------------------------------------------------ selector edges
    def matcher(self, doc_id: uuid.UUID) -> Matcher:
        m = self._matchers.get(doc_id)
        if m is None:
            m = self._matchers[doc_id] = Matcher(self.docs[doc_id], self.view.symbols)
        return m

    def resolve_edges(self, files: Optional[set[uuid.UUID]] = None) -> EdgeResult:
        edges: list[DerivedEdge] = []
        for fid, selectors in self.graph.selectors.items():
            if files is not None and fid not in files:
                continue
            f = self.view.files[fid]
            doc_ids = [fid] if fid in self.docs else list(self.graph.consumers.get(fid, ()))
            if fid in self.docs:
                doc_ids = [fid]
            for sel in selectors:
                edges.extend(self._edges_of(sel, f, doc_ids))
        return EdgeResult(edges)

    def _edges_of(self, sym, sheet, doc_ids) -> list[DerivedEdge]:
        a = attrs_of(sym)
        comps = a.get("compounds") or []
        if not comps or a.get("invalid"):
            return []
        subject = comps[-1]
        if not (subject["ids"] or subject["classes"] or subject["tag"] or subject["attrs"] or subject["pc"]):
            return []                                              # `*` / `&` alone: matches everything, says nothing
        if subject["tag"] is None and not subject["ids"] and not subject["classes"] and not subject["attrs"]:
            if all(p["n"] in ("root",) or p["n"].startswith("-") for p in subject["pc"]) and not subject["pc"]:
                return []
        rule = self.view.symbols.get(sym.parent_id)
        rule_attrs = attrs_of(rule) if rule is not None else {}
        conditions = rule_attrs.get("conditions") or []
        found: list[tuple] = []
        total = 0
        for did in sorted(doc_ids, key=lambda x: self.view.path_of(x)):
            m = self.matcher(did)
            cands = m.candidates(a)
            for e in (cands if cands is not None else m.doc.elements):
                r = m.match(a, e)
                if r in (YES, MAYBE):
                    total += 1
                    if len(found) < MAX_EDGES_PER_SELECTOR:
                        found.append((did, e, r))
        out = []
        for did, e, r in found:
            doc = self.docs[did]
            ev = EvidenceBuilder("selector_match")
            ev.step("selector", text=a.get("text", sym.name)[:160], specificity=a.get("specificity"))
            ev.step("match", document=doc.file.path, element=e.qualified_name[-80:])
            ev.consulted(sheet.path, sheet.parse_status)
            ev.consulted(doc.file.path, doc.file.parse_status)
            if r == MAYBE:
                ev.downgrade("state_dependent")
            if conditions:
                ev.downgrade("conditional_rule")
                ev.detail(conditions=[c.get("type") for c in conditions][:4])
            if a.get("pseudo_elements"):
                ev.downgrade("pseudo_element")
                ev.detail(pseudo_elements=a["pseudo_elements"][:3])
            if doc.templated:
                ev.downgrade("templated_document")
            if rule_attrs.get("layer"):
                ev.detail(layer=rule_attrs["layer"])
            if not self._link_unconditional(did, sheet.file_id):
                ev.downgrade("stylesheet_link_conditional")
            ev.detail(matches=total, truncated=(total > len(found)) or None)
            out.append(DerivedEdge(sym.symbol_id, e.symbol_id, "STYLES", ev.status_if_linked(), "selector_match", ev.build(),
                                   sym.start_line))
        return out

    def _link_unconditional(self, doc_id: uuid.UUID, sheet_id: uuid.UUID) -> bool:
        if doc_id == sheet_id:
            return True
        for ln in self.graph.links.get(doc_id, ()):
            if sheet_id in self.graph.closure(ln.sheet.file_id):
                if ln.unconditional:
                    return True
        return False
