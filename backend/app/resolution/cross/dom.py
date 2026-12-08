"""DOM, class-name, CSS-module and event-handler resolution of the cross-language resolver (see resolver.py for the contract)."""
from __future__ import annotations

import re
from typing import Optional

from app.services.parser.extractors.css_selectors import parse_selector_list

from ..javascript.names import GLOBALS
from ..layer import FileFacts, ReferenceFacts, SymbolFacts
from ..outcomes import Outcome, make_resolution
from ..types import Candidate, EvidenceBuilder, MAX_CANDIDATES, Resolution
from ..web.model import HtmlDoc, attrs_of
from ..web.selectors import MAYBE, NO, UNSUPPORTED, YES

_SINGLE = {"querySelector", "closest", "matches", "jquery"}
_CALLEE = re.compile(r"^[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*$")


def _consult_docs(ev: EvidenceBuilder, view, docs: list[HtmlDoc]) -> None:
    for d in docs:
        ev.consulted(d.file.path, d.file.parse_status)


def _doc_caveats(ev: EvidenceBuilder, doc: HtmlDoc) -> None:
    if doc.templated:
        ev.downgrade("templated_document")
    if doc.file.parse_status != "PARSED":
        ev.downgrade("partial_file")


def resolve_dom(cr, r: ReferenceFacts, f: FileFacts, ev: EvidenceBuilder) -> Resolution:
    k = r.kind
    if k == "JS_DOM_ID":
        return dom_id(cr, r, f, ev)
    if k == "JS_DOM_QUERY":
        return dom_query(cr, r, f, ev)
    if k == "JS_CLASSLIST":
        return classlist(cr, r, f, ev)
    if k == "JS_CSS_MODULE_CLASS":
        return css_module_class(cr, r, f, ev)
    if k == "HTML_EVENT_HANDLER":
        return event_handler(cr, r, f, ev)
    ev.step("unsupported_kind", ref_kind=k)
    return make_resolution(Outcome("UNRESOLVED", "unsupported", reason="unsupported_construct"), ev)


# ---------------------------------------------------------------------------- getElementById, querySelector

def _scope_note(ev: EvidenceBuilder, how: str) -> None:
    ev.step("documents", found_by={"inline": "its own document", "script": "documents that load the script", "all": "every document (none loads this script)"}[how])
    if how == "all":
        ev.downgrade("no_known_document")


def jsx_docs_of(cr, f: FileFacts) -> list[HtmlDoc]:
    d = cr.jsx_doc(f) if f.language in ("javascript", "typescript") else None
    return [d] if d is not None else []


def dom_id(cr, r: ReferenceFacts, f: FileFacts, ev: EvidenceBuilder) -> Resolution:
    docs, how = cr.docs_of(f)
    ev.step("lookup", id=r.name[:100], via=r.qualifier)
    _consult_docs(ev, cr.view, docs if how != "all" else docs[:12])
    matches: list[tuple[HtmlDoc, SymbolFacts]] = [(d, e) for d in docs for e in d.ids.get(r.name, ())]
    jsx = jsx_docs_of(cr, f)
    jsx_matches = [(d, e) for d in jsx for e in d.ids.get(r.name, ())]
    if not matches and jsx_matches:
        matches, how = jsx_matches, "jsx"
        ev.step("documents", found_by="JSX elements of this file")
        ev.downgrade("jsx_rendered_at_run_time")
    else:
        _scope_note(ev, how)
        if how == "all":
            for d in docs:
                ev.consulted(d.file.path, d.file.parse_status)
    if not matches:
        ev.caveat("elements_may_be_created_dynamically")
        if any(d.templated for d in docs):
            ev.caveat("a_document_is_generated_by_a_template")
        return make_resolution(Outcome("UNRESOLVED", "not_found", reason="id_not_found"), ev)
    if len(matches) > 1:
        ev.step("several", count=len(matches))
        return make_resolution(Outcome("AMBIGUOUS", "several_elements", reason="multiple_providers",
                                       candidates=[Candidate(symbol_id=e.symbol_id, reason=d.file.path) for d, e in matches]), ev)
    d, e = matches[0]
    _doc_caveats(ev, d)
    ev.step("element", document=d.file.path, line=e.start_line)
    return make_resolution(Outcome("LINK", "element_by_id", symbol_id=e.symbol_id, member_kind="symbol"), ev)


def dom_query(cr, r: ReferenceFacts, f: FileFacts, ev: EvidenceBuilder) -> Resolution:
    sels = parse_selector_list(r.name)
    ev.step("lookup", selector=r.name[:120], via=r.qualifier)
    if not sels or any(s.get("invalid") for s in sels):
        ev.step("selector_invalid")
        return make_resolution(Outcome("UNRESOLVED", "bad_selector", reason="unsupported_construct"), ev)
    docs, how = cr.docs_of(f)
    docs = docs + [d for d in jsx_docs_of(cr, f)]
    _consult_docs(ev, cr.view, docs[:12])
    if how == "all":
        ev.downgrade("no_known_document")
    if r.extra.get("library"):
        ev.downgrade("library_assumed")
    ev.step("documents", count=len(docs), found_by=how)
    per_doc: list[tuple[HtmlDoc, list[tuple[SymbolFacts, int]]]] = []
    unsupported = False
    for d in docs:
        m = cr.matcher(d)
        hits: list[tuple[SymbolFacts, int]] = []
        for sel in sels:
            cands = m.candidates(sel)
            for e in (cands if cands is not None else d.elements):
                res = m.match(sel, e)
                if res == UNSUPPORTED:
                    unsupported = True
                elif res in (YES, MAYBE):
                    hits.append((e, res))
        hits = sorted({e.symbol_id: (e, res) for e, res in hits}.values(), key=lambda t: (t[0].start_line, t[0].qualified_name))
        if hits:
            per_doc.append((d, hits))
    if not per_doc:
        if unsupported:
            ev.caveat("selector_uses_an_unsupported_pseudo_class")
        ev.caveat("elements_may_be_created_dynamically")
        return make_resolution(Outcome("UNRESOLVED", "no_match", reason="no_static_match"), ev)
    single = (r.qualifier in _SINGLE) or r.extra.get("library") == "jquery" and r.qualifier == "jquery"
    total = sum(len(h) for _, h in per_doc)
    if r.qualifier in ("closest", "matches"):
        ev.downgrade("relative_to_an_unknown_element")
    if single:
        if len(per_doc) > 1:
            ev.step("several_documents", count=len(per_doc))
            return make_resolution(Outcome("AMBIGUOUS", "several_documents", reason="multiple_providers", candidates=[
                Candidate(symbol_id=h[0][0].symbol_id, reason=d.file.path) for d, h in per_doc]), ev)
        d, hits = per_doc[0]
        first, res = hits[0]
        _doc_caveats(ev, d)
        if res == MAYBE:
            ev.downgrade("state_dependent")
        if len(hits) > 1:
            ev.downgrade(f"first_of_{len(hits)}_matches")
        if d.file.language != "html" or d.file.file_id in {x.file.file_id for x in cr.docs.values()} is False:
            pass
        return make_resolution(Outcome("LINK", "selector_first_match", symbol_id=first.symbol_id, member_kind="symbol"), ev)
    # a set of elements: the document is the target
    ev.detail(matches=total, documents=len(per_doc))
    if len(per_doc) > 1:
        return make_resolution(Outcome("AMBIGUOUS", "several_documents", reason="multiple_providers",
                                       candidates=[Candidate(file_id=d.file.file_id, reason=f"{len(h)} match(es)") for d, h in per_doc]), ev)
    d, hits = per_doc[0]
    _doc_caveats(ev, d)
    if any(res == MAYBE for _, res in hits):
        ev.downgrade("state_dependent")
    return make_resolution(Outcome("LINK", "selector_matches_in_document", file_id=d.file.file_id, member_kind="module"), ev)


# ---------------------------------------------------------------------------- classes

def class_targets(selectors: list[SymbolFacts], name: str) -> tuple[list[SymbolFacts], list[SymbolFacts]]:
    """(plain selectors `.name` alone, every selector that mentions the class), in source order."""
    mentions, plain = [], []
    for s in selectors:
        a = attrs_of(s)
        comps = a.get("compounds") or []
        if not comps:
            continue
        if any(name in c.get("classes", ()) for c in comps):
            mentions.append(s)
            if len(comps) == 1 and comps[0]["classes"] == [name] and not comps[0]["tag"] and not comps[0]["ids"] and not comps[0]["attrs"] \
                    and not comps[0]["pc"] and not comps[0]["pe"] and not attrs_of(s).get("scope"):
                plain.append(s)
    key = lambda s: (s.file_id, s.start_line, s.qualified_name)           # noqa: E731
    return sorted(plain, key=key), sorted(mentions, key=key)


def _visible_selectors(cr, f: FileFacts, docs: list[HtmlDoc], how: str, ev: EvidenceBuilder) -> tuple[list[SymbolFacts], str]:
    files: dict = {}
    for d in docs if how != "all" else []:
        for sid in cr.graph.doc_sheets(d.file.file_id):
            files[sid] = True
    for _, css in cr.style_imports.get(f.file_id, ()):
        for sid in cr.graph.closure(css.file_id):
            files[sid] = True
    source = "documents_and_imports"
    if not files:
        files = {fid: True for fid in cr.graph.selectors}
        source = "every_stylesheet"
        ev.downgrade("stylesheet_unknown")
    sels: list[SymbolFacts] = []
    for fid in sorted(files, key=lambda x: cr.view.path_of(x)):
        ev.consulted(cr.view.path_of(fid), cr.view.file(fid).parse_status)
        sels += cr.graph.selectors.get(fid, [])
    return sels, source


def classlist(cr, r: ReferenceFacts, f: FileFacts, ev: EvidenceBuilder) -> Resolution:
    docs, how = cr.docs_of(f)
    ev.step("lookup", class_name=r.name[:80], operation=r.qualifier)
    sels, source = _visible_selectors(cr, f, docs, how, ev)
    plain, mentions = class_targets(sels, r.name)
    ev.step("selectors", mentioning=len(mentions), plain=len(plain), found_through=source)
    if r.extra.get("library"):
        ev.downgrade("library_assumed")
    ev.downgrade("applied_at_run_time")                        # a class toggled by script styles something only when the page runs: never EXACT
    if not mentions:
        return make_resolution(Outcome("UNRESOLVED", "no_rule", reason="definition_not_found"), ev)
    if len(plain) == 1:
        return make_resolution(Outcome("LINK", "plain_class_rule", symbol_id=plain[0].symbol_id, member_kind="symbol"), ev)
    pool = plain if len(plain) > 1 else mentions
    if len(pool) == 1:
        ev.downgrade("no_plain_definition")
        return make_resolution(Outcome("LINK", "class_in_selector", symbol_id=pool[0].symbol_id, member_kind="symbol"), ev)
    return make_resolution(Outcome("AMBIGUOUS", "several_rules", reason="multiple_providers",
                                   candidates=[Candidate(symbol_id=s.symbol_id, reason=f"line {s.start_line}") for s in pool]), ev)


def css_module_class(cr, r: ReferenceFacts, f: FileFacts, ev: EvidenceBuilder) -> Resolution:
    spec = r.extra.get("module")
    ev.step("lookup", class_name=r.name[:80], module=str(spec)[:100])
    if not spec or not str(spec).startswith((".", "/")):
        return make_resolution(Outcome("UNRESOLVED", "module_unknown", reason="module_not_found"), ev)
    lk = cr.urls.lookup(str(spec), f, None)
    if lk.kind != "FILE" or lk.file.language != "css":
        ev.step("module_not_found", via=lk.via)
        return make_resolution(Outcome("UNRESOLVED", "not_found", reason="resource_not_found"), ev)
    css = lk.file
    ev.consulted(css.path, css.parse_status)
    plain, mentions = class_targets(cr.graph.selectors.get(css.file_id, []), r.name)
    ev.step("selectors", mentioning=len(mentions), plain=len(plain), module=css.path)
    if css.parse_status != "PARSED":
        ev.downgrade("partial_file")
    if not mentions:
        return make_resolution(Outcome("UNRESOLVED", "no_rule", reason="definition_not_found"), ev)
    if len(plain) == 1:
        return make_resolution(Outcome("LINK", "css_module_class", symbol_id=plain[0].symbol_id, member_kind="symbol"), ev)
    pool = plain if len(plain) > 1 else mentions
    if len(pool) == 1:
        ev.downgrade("no_plain_definition")
        return make_resolution(Outcome("LINK", "css_module_class", symbol_id=pool[0].symbol_id, member_kind="symbol"), ev)
    return make_resolution(Outcome("AMBIGUOUS", "several_rules", reason="multiple_providers",
                                   candidates=[Candidate(symbol_id=s.symbol_id, reason=f"line {s.start_line}") for s in pool]), ev)


# ---------------------------------------------------------------------------- inline event handlers

def _scripts_of(cr, doc: HtmlDoc) -> tuple[list[SymbolFacts], list[tuple[FileFacts, bool]]]:
    """(inline <script> entities, [(external script file, is_module)]) of a document."""
    inline = [s for s in doc.elements if s.type == "HTML_SCRIPT" and attrs_of(s).get("inline") and attrs_of(s).get("language") == "javascript"]
    ext = []
    for (did, sid), info in cr.script_info.items():
        if did == doc.file.file_id:
            ext.append((cr.view.file(sid), info["module"]))
    return inline, ext


def event_handler(cr, r: ReferenceFacts, f: FileFacts, ev: EvidenceBuilder) -> Resolution:
    callee = r.extra.get("callee")
    doc = cr.docs.get(f.file_id)
    ev.step("handler", event=r.qualifier, code=r.name[:100], callee=callee)
    if doc is None:
        return make_resolution(Outcome("UNRESOLVED", "no_document", reason="unsupported_construct"), ev)
    if not callee or not _CALLEE.match(callee):
        ev.step("not_a_simple_call")
        return make_resolution(Outcome("UNRESOLVED", "inline_code", reason="unsupported_construct"), ev)
    head, _, member = callee.partition(".")
    inline, ext = _scripts_of(cr, doc)
    found: list[tuple[SymbolFacts, str]] = []
    module_only: list[SymbolFacts] = []
    for s in inline:
        ev.consulted(f.path, f.parse_status)
        is_mod = bool(attrs_of(s).get("is_module"))
        for c in cr.view.children.get(s.symbol_id, ()):
            if c.name == head and c.type in ("FUNCTION", "CLASS"):
                (module_only if is_mod else found).append(c) if is_mod else found.append((c, "inline"))
    for file, is_mod in ext:
        ev.consulted(file.path, file.parse_status)
        for s in cr.view.symbols_by_file.get(file.file_id, ()):
            if s.parent_id is None and s.name == head and s.type in ("FUNCTION", "CLASS") and s.qualified_name == s.name:
                if is_mod:
                    module_only.append(s)
                else:
                    found.append((s, "external"))
    if member:
        pick = []
        for sym, how in found:
            if sym.type == "CLASS":
                pick += [(c, how) for c in cr.view.children.get(sym.symbol_id, ()) if c.name == member and c.type in ("METHOD", "FUNCTION") and "static" in c.tags]
        found = pick
        ev.downgrade("member_of_a_global_class")
    if not found:
        if module_only:
            ev.step("module_script_only", symbols=len(module_only))
            return make_resolution(Outcome("UNRESOLVED", "module_scope", reason="not_a_global"), ev)
        if head in GLOBALS and not member or head in GLOBALS:
            return make_resolution(Outcome("EXTERNAL", "builtin", external={"origin": "browser_global", "name": callee}), ev)
        return make_resolution(Outcome("UNRESOLVED", "no_function", reason="definition_not_found"), ev)
    if len(found) > 1:
        return make_resolution(Outcome("AMBIGUOUS", "several_functions", reason="multiple_providers",
                                       candidates=[Candidate(symbol_id=s.symbol_id, reason=how) for s, how in found]), ev)
    sym, how = found[0]
    if how == "external":
        ev.downgrade("external_script_assumed_classic")
    _doc_caveats(ev, doc)
    ev.step("function", scope=how, line=sym.start_line)
    return make_resolution(Outcome("LINK", "global_function", symbol_id=sym.symbol_id, member_kind="symbol"), ev)
