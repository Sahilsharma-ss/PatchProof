"""
CrossResolver: relationships BETWEEN languages (design doc 17, sections 7-8). It owns the reference kinds that name something in another language and reads, as
facts, which documents load which scripts and stylesheets (the `<script>` / `<link>` / `@import` references the web resolver resolves).

A script has no DOM of its own: the elements a script's lookups can reach are those of the documents that load it (directly through `<script src>`, or through
the relative `import` graph from such a script); inline scripts see their own document. A script that no document loads is looked up against every document and the
result is capped at INFERRED (`no_known_document`). JSX / TSX elements are the DOM of their own component file.

  JS_DOM_ID            the element with that id in the candidate documents: EXACT for one element of a complete, non-templated document, AMBIGUOUS for several,
                       UNRESOLVED when none (`elements_may_be_created_dynamically`). A JSX element with that static id in the same file counts the same way.
  JS_DOM_QUERY         the selector is matched with the three-valued matcher of the web resolver. A single-result query links the first match; querySelectorAll /
                       closest / matches link the DOCUMENT (the set is not one entity) with the match count as evidence.
  JS_CLASSLIST         the CSS selectors that mention the class in the stylesheets those documents (or the file's own style imports) use: a plain `.name` rule is
                       preferred; never EXACT (the class is applied at run time)
  JS_CSS_MODULE_CLASS  the selector of that class in the imported CSS module: EXACT for exactly one plain definition, AMBIGUOUS for several, UNRESOLVED when the module has none
  JS_STYLE_IMPORT      the stylesheet file; a package (`bootstrap/...`) is EXTERNAL; an alias or unresolvable path is UNRESOLVED
  HTML_EVENT_HANDLER   the function the inline handler calls, among the functions of the scripts of its document (inline functions, classic external scripts);
                       a module script does not export to `window` (`not_a_global`); a browser built-in (`alert`) is EXTERNAL
  EMBEDDED_SQL_*       resolved by the SQL resolver against the final state of the repository's schema (migrations replayed)
  ORM_*_MAPPING        the table and column an explicit mapping names, in the same schema model; an implicit name (JPA default, field name) is INFERRED, several plausible
                       names AMBIGUOUS
STYLES_JSX edges: a selector of a stylesheet imported by a JSX/TSX file may style that file's JSX elements (static classes; CSS-module classes through `styles.x`);
always INFERRED.
resolver optimisation given by me was to improve the size from varchar(40) to varchar(120) so that there is no overflow to keep the track of resolution.
"""
from __future__ import annotations

import uuid
from dataclasses import replace as dc_replace
from typing import Optional

from app.services.parser.extractors.css_selectors import parse_selector_list

from ..base import LanguageResolver
from ..javascript.names import GLOBALS
from ..layer import FileFacts, LayerView, ReferenceFacts, SymbolFacts
from ..outcomes import Outcome, make_resolution
from ..reference_kinds import kinds_of
from ..sql.resolver import SqlResolver
from ..types import Candidate, DerivedEdge, EdgeResult, EvidenceBuilder, MAX_CANDIDATES, Resolution
from ..web.graph import WebGraph
from ..web.model import HtmlDoc, attrs_of, build_docs
from ..web.selectors import MAYBE, Matcher, NO, UNSUPPORTED, YES
from ..web.urls import UrlIndex, normalize

RESOLVER_VERSION = 1
SCRIPT_LANGS = ("javascript", "typescript")
_JS_EXT = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts")
MAX_EDGES_PER_SELECTOR = 50
_SQL_KINDS = {"EMBEDDED_SQL_TABLE", "EMBEDDED_SQL_COLUMN"}


class CrossResolver(LanguageResolver):
    name = "cross"
    languages = ("javascript", "typescript", "python", "java", "html", "css", "sql")
    version = RESOLVER_VERSION
    handles_imports = False
    handles_references = True
    reference_kinds = kinds_of("cross")
    context_reference_kinds = ("HTML_SCRIPT_SRC", "HTML_STYLESHEET_LINK", "CSS_IMPORT")
    handles_edges = True
    edge_types = ("STYLES_JSX",)
    index_all_files = True

    def __init__(self, view: LayerView):
        super().__init__(view)
        self.urls = UrlIndex(view)
        self.docs = build_docs(view)
        self.graph = WebGraph(view, self.urls, self.docs)
        self.sql = SqlResolver(view)
        self._matchers: dict[int, Matcher] = {}
        self._jsx: dict[tuple, HtmlDoc] = {}
        self._bundle: dict[uuid.UUID, set[uuid.UUID]] = {}
        self.script_docs: dict[uuid.UUID, list[uuid.UUID]] = {}
        self.script_info: dict[tuple, dict] = {}
        self._build_script_links()
        self.style_imports: dict[uuid.UUID, list[tuple[ReferenceFacts, FileFacts]]] = {}
        self._build_style_imports()

    def resolve_imports(self, files=None) -> dict:
        return {}

    # ------------------------------------------------------------------ the static graph
    def _build_script_links(self) -> None:
        for did, doc in self.docs.items():
            f = doc.file
            for r in self.view.references_by_file.get(did, ()):
                if r.kind != "HTML_SCRIPT_SRC" or r.dynamic:
                    continue
                lk = self.urls.lookup(r.name, f, doc.base_href)
                if lk.kind == "FILE" and lk.file.language in SCRIPT_LANGS:
                    self.script_info[(did, lk.file.file_id)] = {"module": (r.extra.get("script_type") or "") == "module", "ref": r.name}
                    for member in self.bundle(lk.file.file_id):
                        lst = self.script_docs.setdefault(member, [])
                        if did not in lst:
                            lst.append(did)

    def bundle(self, entry: uuid.UUID) -> set[uuid.UUID]:
        """The script and every script it imports through relative specifiers (transitively): what a bundler would put on the page."""
        got = self._bundle.get(entry)
        if got is not None:
            return got
        seen = {entry}
        stack = [entry]
        while stack:
            cur = stack.pop()
            importer = self.view.file(cur)
            for imp in self.view.imports_by_file.get(cur, ()):
                if not imp.module.startswith("."):
                    continue
                tgt = self._module_file(imp.module, importer)
                if tgt is not None and tgt.file_id not in seen and tgt.language in SCRIPT_LANGS:
                    seen.add(tgt.file_id)
                    stack.append(tgt.file_id)
        self._bundle[entry] = seen
        return seen

    def _module_file(self, spec: str, importer: FileFacts) -> Optional[FileFacts]:
        directory = importer.path.rsplit("/", 1)[0] if "/" in importer.path else ""
        base = normalize(f"{directory}/{spec}" if directory else spec)
        if base is None:
            return None
        paths = self.urls.by_path
        if base in paths and base.endswith(_JS_EXT):
            return paths[base]
        stem = base[:-3] if base.endswith(".js") else base
        for cand in [base + e for e in _JS_EXT] + [stem + e for e in _JS_EXT] + [f"{base}/index{e}" for e in _JS_EXT]:
            if cand in paths:
                return paths[cand]
        return None

    def _build_style_imports(self) -> None:
        for fid, f in self.view.files.items():
            if f.language not in SCRIPT_LANGS:
                continue
            for r in self.view.references_by_file.get(fid, ()):
                if r.kind != "JS_STYLE_IMPORT" or r.dynamic:
                    continue
                lk = self.urls.lookup(r.name, f, None) if r.name.startswith((".", "/")) else None
                if lk is not None and lk.kind == "FILE" and lk.file.language == "css":
                    self.style_imports.setdefault(fid, []).append((r, lk.file))

    def docs_of(self, f: FileFacts) -> tuple[list[HtmlDoc], str]:
        """(candidate documents, how they were found: inline | script | all)."""
        if f.file_id in self.docs:
            return [self.docs[f.file_id]], "inline"
        ids = self.script_docs.get(f.file_id)
        if ids:
            return [self.docs[i] for i in sorted(ids, key=lambda x: self.view.path_of(x))], "script"
        return [self.docs[i] for i in sorted(self.docs, key=lambda x: self.view.path_of(x))], "all"

    def matcher(self, doc: HtmlDoc) -> Matcher:
        m = self._matchers.get(id(doc))                     # a JSX file has one pseudo document per CSS module: key by the document, not the file
        if m is None:
            m = self._matchers[id(doc)] = Matcher(doc, self.view.symbols)
        return m

    # ------------------------------------------------------------------ JSX documents
    def jsx_doc(self, f: FileFacts, module_file: Optional[FileFacts] = None) -> Optional[HtmlDoc]:
        """The JSX elements of a component file as a pseudo document (module classes replace static classes when `module_file` is a CSS module)."""
        key = (f.file_id, module_file.file_id if module_file is not None else None)
        if key in self._jsx:
            return self._jsx[key]
        els = [s for s in self.view.symbols_by_file.get(f.file_id, ()) if s.type == "JSX_ELEMENT"]
        if not els:
            self._jsx[key] = None                          # type: ignore[assignment]
            return None
        doc = HtmlDoc(f, templated=True)                   # rendering depends on state: never a proven static DOM
        elements = []
        for s in sorted(els, key=lambda s: (s.start_line, attrs_of(s).get("column", 0), s.qualified_name)):
            if module_file is not None:
                a = attrs_of(s)
                mc = [m["name"] for m in a.get("module_classes", ()) if self._same_module(m["module"], f, module_file)]
                s = dc_replace(s, extra={**s.extra, "attrs": {**a, "classes": mc, "attrs": {"class": " ".join(mc)} if mc else {}}})
            elements.append(s)
        by_id = {s.symbol_id: s for s in elements}
        doc.elements = elements
        for s in elements:
            a = attrs_of(s)
            if a.get("id"):
                doc.ids.setdefault(a["id"], []).append(s)
            doc.by_qn[s.qualified_name] = s
            doc.parent[s.symbol_id] = by_id.get(s.parent_id)
            if s.parent_id is not None and s.parent_id in by_id:
                doc.children.setdefault(s.parent_id, []).append(s)
        self._jsx[key] = doc
        return doc

    def _same_module(self, spec: str, importer: FileFacts, css: FileFacts) -> bool:
        lk = self.urls.lookup(spec, importer, None) if spec.startswith((".", "/")) else None
        return lk is not None and lk.kind == "FILE" and lk.file.file_id == css.file_id

    # ------------------------------------------------------------------ dispatch
    def resolve_references(self, files: Optional[set[uuid.UUID]] = None) -> dict[uuid.UUID, Resolution]:
        out: dict[uuid.UUID, Resolution] = {}
        own = set(self.reference_kinds)
        for r in self.view.references.values():
            if r.kind not in own or (files is not None and r.file_id not in files):
                continue
            f = self.view.files[r.file_id]
            ev = EvidenceBuilder("cross_language")
            ev.consulted(f.path, f.parse_status)
            try:
                out[r.ref_id] = self._one(r, f, ev)
            except Exception as exc:                                       # noqa: BLE001 - one bad reference must not stop the others
                ev2 = EvidenceBuilder("cross_language").step("error", type=type(exc).__name__)
                ev2.consulted(f.path, f.parse_status)
                out[r.ref_id] = make_resolution(Outcome("UNRESOLVED", "cross_language", reason="unsupported_construct"), ev2)
        return out

    def _one(self, r: ReferenceFacts, f: FileFacts, ev: EvidenceBuilder) -> Resolution:
        k = r.kind
        if k in _SQL_KINDS:
            return self._embedded_sql(r, f)
        if k in ("ORM_TABLE_MAPPING", "ORM_COLUMN_MAPPING"):
            from .data import resolve_mapping
            return resolve_mapping(self, r, f, ev)
        if r.dynamic:
            ev.step("dynamic", value=r.name[:100], why=r.extra.get("why"))
            return make_resolution(Outcome("UNRESOLVED", "dynamic_value", reason="dynamic_value"), ev)
        if k == "JS_STYLE_IMPORT":
            return self._style_import(r, f, ev)
        from .dom import resolve_dom
        return resolve_dom(self, r, f, ev)

    def _embedded_sql(self, r: ReferenceFacts, f: FileFacts) -> Resolution:
        owner = self.view.symbols.get(r.source_symbol_id) if r.source_symbol_id else None
        dialect = attrs_of(owner).get("dialect", "standard") if owner is not None else "standard"
        return self.sql.resolve_embedded(r, f, dialect)

    # ------------------------------------------------------------------ stylesheet imports
    def _style_import(self, r: ReferenceFacts, f: FileFacts, ev: EvidenceBuilder) -> Resolution:
        from ..web.html_refs import lookup_outcome
        spec = r.name
        ev.step("import", spec=spec[:120])
        if spec.startswith((".", "/")):
            lk = self.urls.lookup(spec, f, None)
            return make_resolution(lookup_outcome(lk, ev, spec, f), ev)
        top = spec.split("/")[0]
        if spec.startswith(("@/", "~", "#")):
            ev.caveat("path_alias")
            return make_resolution(Outcome("UNRESOLVED", "alias", reason="module_not_found"), ev)
        if top in self.urls.dirs and not spec.startswith("@"):
            ev.caveat("bare_specifier_names_a_repository_directory")
            return make_resolution(Outcome("UNRESOLVED", "not_found", reason="module_not_found"), ev)
        pkg = "/".join(spec.split("/")[:2]) if spec.startswith("@") else top
        return make_resolution(Outcome("EXTERNAL", "package_stylesheet", external={"origin": "third_party", "module": pkg}), ev)

    # ------------------------------------------------------------------ what a file's results depend on without naming it
    def implicit_dependencies(self) -> dict[uuid.UUID, set[uuid.UUID]]:
        """A script's results depend on every document that loads it and what they load; a document's on its scripts; a JSX file's on the stylesheets it imports."""
        out: dict[uuid.UUID, set[uuid.UUID]] = {}
        for sid, dids in self.script_docs.items():
            deps = set(dids)
            for d in dids:
                deps |= set(self.graph.doc_sheets(d))
            out.setdefault(sid, set()).update(deps - {sid})
        for did in self.docs:
            deps = {sid for (d, sid) in self.script_info if d == did}
            for s in list(deps):
                deps |= self.bundle(s)
            deps |= set(self.graph.doc_sheets(did))
            out.setdefault(did, set()).update(deps - {did})
        for fid, items in self.style_imports.items():
            out.setdefault(fid, set()).update(css.file_id for _, css in items)
        for fid, f in self.view.files.items():
            if f.language == "css":
                out.setdefault(fid, set()).update(j for j, items in self.style_imports.items() if any(c.file_id == fid for _, c in items))
        # whatever the SQL resolver reads: the schema history
        for fid, deps in self.sql.implicit_dependencies().items():
            out.setdefault(fid, set()).update(deps)
        sql_files = {x.file_id for g in self.sql.model.groups for x in g.files}
        if sql_files:
            for fid, f in self.view.files.items():
                if f.language in ("python", "javascript", "typescript", "java"):
                    out.setdefault(fid, set()).update(sql_files)
        return out

    # ------------------------------------------------------------------ STYLES_JSX edges
    def resolve_edges(self, files: Optional[set[uuid.UUID]] = None) -> EdgeResult:
        edges: list[DerivedEdge] = []
        for jid, items in self.style_imports.items():
            jf = self.view.files[jid]
            for r, css in items:
                if files is not None and css.file_id not in files:
                    continue
                is_module = bool(r.extra.get("module")) or ".module." in css.path.lower()
                doc = self.jsx_doc(jf, css if is_module else None)
                if doc is None:
                    continue
                m = self.matcher(doc)
                for sel in self.graph.selectors.get(css.file_id, ()):
                    edges.extend(self._jsx_edges(sel, css, jf, doc, m, is_module))
        # one edge per (selector, element) even when several files import the stylesheet
        seen, unique = set(), []
        for e in edges:
            key = (e.source_id, e.target_id)
            if key not in seen:
                seen.add(key)
                unique.append(e)
        return EdgeResult(unique)

    def _jsx_edges(self, sym: SymbolFacts, css: FileFacts, jf: FileFacts, doc: HtmlDoc, m: Matcher, is_module: bool) -> list[DerivedEdge]:
        a = attrs_of(sym)
        comps = a.get("compounds") or []
        if not comps or a.get("invalid"):
            return []
        subject = comps[-1]
        if not (subject["ids"] or subject["classes"] or subject["tag"] or subject["attrs"]):
            return []
        found = []
        total = 0
        cands = m.candidates(a)
        for e in (cands if cands is not None else doc.elements):
            ok = m.match(a, e)
            if ok in (YES, MAYBE):
                total += 1
                if len(found) < MAX_EDGES_PER_SELECTOR:
                    found.append(e)
        rule = self.view.symbols.get(sym.parent_id)
        conditions = attrs_of(rule).get("conditions") if rule is not None else None
        out = []
        for e in found:
            ev = EvidenceBuilder("jsx_selector_match")
            ev.step("selector", text=a.get("text", sym.name)[:160], specificity=a.get("specificity"))
            ev.step("element", component=jf.path, line=e.start_line)
            ev.consulted(css.path, css.parse_status)
            ev.consulted(jf.path, jf.parse_status)
            ev.downgrade("jsx_rendered_at_run_time")
            if attrs_of(e).get("dynamic_class") and not is_module:
                ev.downgrade("dynamic_class_expression")
            if conditions:
                ev.downgrade("conditional_rule")
            ev.detail(matches=total, truncated=(total > len(found)) or None, css_module=is_module or None)
            out.append(DerivedEdge(sym.symbol_id, e.symbol_id, "STYLES_JSX", ev.status_if_linked(), "jsx_selector_match", ev.build(), sym.start_line))
        return out
