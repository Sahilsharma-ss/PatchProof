"""
HTML extractor (tree-sitter-html). Handles .html .htm .xhtml.

An HTML document is not a program: it has no functions, classes or calls. The extractor therefore reports what the document
DECLARES (elements, ids, classes, forms, controls, scripts, styles) as entities, and what it REFERENCES (scripts, stylesheets,
links, resources, labels, ids, event handlers) as `ReferenceInfo` facts. Resolution is done elsewhere (app/resolution/web).

Entities (`SymbolInfo`, `symbol_type`), nested like the markup:
  HTML_ELEMENT  any element; HTML_FORM <form>; HTML_INPUT input/select/textarea/button/output/meter/progress;
  HTML_SCRIPT   <script> (inline JavaScript declarations become its children); HTML_STYLE <style> (the CSS extractor fills it).
  name          tag with #id and .classes (`div#main.card`), qualified_name `/html[1]/body[1]/div[2]` (sibling index per tag).
  attributes    tag, id, classes, attrs (all, clipped), data (data-*), text (short), depth, column/end_column, semantic,
                custom_element, void, self_closing, for forms: action/method; for controls: control (kind), name, type;
                for scripts: src, script_type, inline, language, content_start_line; for links: rel, href.
  tags          semantic, custom_element, void, self_closing, inline_script, inline_style, has_event_handlers, templated.

References (kinds in app/resolution/reference_kinds.py): HTML_SCRIPT_SRC, HTML_STYLESHEET_LINK, HTML_LINK_RESOURCE,
HTML_IMG_SRC, HTML_MEDIA_SRC, HTML_ANCHOR_HREF, HTML_FRAGMENT, HTML_FORM_ACTION, HTML_LABEL_FOR, HTML_ID_REF, HTML_ID_DECL,
HTML_EVENT_HANDLER. A value built by a template engine is kept with `dynamic=True` and never resolved.

File attributes: doctype, lang, charset, title, base_href, element_count, template_engine (set when the markup contains
template markers: the DOM is then NOT the static DOM), has_errors, truncated.

Dynamically generated HTML (innerHTML, createElement, frameworks) is invisible here by construction; resolvers treat a negative
result about such a document as unproven.

Limits: ELEMENT_LIMIT elements per file and MAX_DEPTH nesting levels (the file is stored PARTIAL beyond them).
"""
from __future__ import annotations

import html as _html
import re
from pathlib import Path
from typing import Optional

import tree_sitter_html as _tshtml
from tree_sitter import Language, Node, Parser

from app.services.parser.extractors.base_extractor import BaseExtractor
from app.services.parser.extractors.web_common import (clip, has_template_marker, split_url, template_engine_of,
                                                       classify_url)
from app.services.parser.models.parser_models import FileInfo, ReferenceInfo, SymbolInfo

ELEMENT_LIMIT = 30_000
MAX_DEPTH = 300
MAX_ATTRS = 60
ATTR_CLIP = 300

VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())
SEMANTIC = frozenset("header nav main section article aside footer figure figcaption details summary dialog time mark "
                     "address hgroup search menu".split())
CONTROLS = frozenset("input select textarea button output meter progress".split())
LABELABLE = frozenset("input select textarea button output meter progress".split())
_CUSTOM = re.compile(r"^[a-z][a-z0-9._]*-[a-z0-9._\-]*$")
_JS_TYPES = {"", "module", "text/javascript", "application/javascript", "text/ecmascript", "application/ecmascript",
             "text/jsx", "text/babel"}
_ID_LIST_ATTRS = {"aria-labelledby", "aria-describedby", "aria-controls", "aria-owns", "aria-activedescendant",
                  "aria-details", "aria-flowto", "aria-errormessage", "headers", "popovertarget", "commandfor"}
_ID_SINGLE_ATTRS = {"form", "list"}
_TEXT_TAGS = frozenset("a button label legend title h1 h2 h3 h4 h5 h6 option summary th caption figcaption".split())

_PARSER: Optional[Parser] = None


def _parser() -> Parser:
    global _PARSER
    if _PARSER is None:
        _PARSER = Parser(Language(_tshtml.language()))
    return _PARSER


class _Elem:
    """An element being built: its symbol and what the post-passes need."""
    __slots__ = ("sym", "tag", "attrs", "parent", "children", "start_tag")

    def __init__(self, sym: SymbolInfo, tag: str, attrs: dict, parent: "Optional[_Elem]"):
        self.sym, self.tag, self.attrs, self.parent = sym, tag, attrs, parent
        self.children: list[_Elem] = []


class HtmlExtractor(BaseExtractor):
    language = "html"
    extensions = (".html", ".htm", ".xhtml")

    def extract_source(self, source: str, file_path: str | Path = "<string>", encoding: str = "utf-8") -> FileInfo:
        path = Path(file_path)
        info = self._new_file_info(path, source, encoding)
        try:
            _Walk(self, info, source).run()
        except Exception as exc:                                    # an extractor bug must not stop a scan
            if self.raise_on_error:
                raise
            return self._failure(path, f"{type(exc).__name__}: {exc}")
        return info


class _Walk:
    def __init__(self, ex: HtmlExtractor, info: FileInfo, source: str):
        self.ex, self.info, self.source = ex, info, source
        self.data = source.encode("utf-8", errors="replace")
        self.rel = info.relative_path
        self.count = 0
        self.truncated = False
        self.roots: list[_Elem] = []
        self.all: list[_Elem] = []
        self.errors: list[int] = []

    # ------------------------------------------------------------------ helpers
    def text(self, node: Node) -> str:
        return self.data[node.start_byte:node.end_byte].decode("utf-8", errors="replace")

    def ref(self, kind, name, node: Node, owner: _Elem | None, qualifier=None, dynamic=None, **attributes):
        name = name.strip() if isinstance(name, str) else name
        self.info.references.append(ReferenceInfo(
            kind=kind, name=name, start_line=node.start_point.row + 1, end_line=node.end_point.row + 1,
            column=node.start_point.column, owner=owner.sym.symbol_id if owner else None, qualifier=qualifier,
            dynamic=has_template_marker(name) if dynamic is None else dynamic, attributes=attributes))

    # ------------------------------------------------------------------ driver
    def run(self) -> None:
        tree = _parser().parse(self.data)
        root = tree.root_node
        counters: dict = {}
        for child in root.children:
            self.visit(child, None, 0, counters)
        self.post_labels()
        self.file_attributes(root)
        errs = self.error_lines(root)
        msgs = []
        if errs:
            msgs.append(f"syntax errors near line(s) {', '.join(map(str, errs[:10]))}"
                        f"{' ...' if len(errs) > 10 else ''}; the recovered markup is kept")
        if self.truncated:
            msgs.append(f"more than {ELEMENT_LIMIT} elements or deeper than {MAX_DEPTH} levels; the rest is not extracted")
        if msgs:
            self.info.parse_error = "; ".join(filter(None, [self.info.parse_error, *msgs]))
        self.info.symbols = [r.sym for r in self.roots]

    def error_lines(self, root: Node) -> list[int]:
        if not root.has_error:
            return []
        out: list[int] = []
        stack = [root]
        while stack and len(out) < 50:
            n = stack.pop()
            if n.type == "ERROR" or n.is_missing:
                out.append(n.start_point.row + 1)
            elif n.has_error:
                stack.extend(reversed(n.children))
        return sorted(set(out))

    # ------------------------------------------------------------------ nodes
    def visit(self, node: Node, parent: Optional[_Elem], depth: int, counters: dict) -> None:
        if node.type in ("element", "script_element", "style_element"):
            self.element(node, parent, depth, counters)
        elif node.type == "doctype":
            self.info.attributes["doctype"] = clip(self.text(node).strip(), 120)
        elif node.type == "ERROR":
            # erroneous region: elements inside it are still found
            for ch in node.children:
                self.visit(ch, parent, depth, counters)

    def element(self, node: Node, parent: Optional[_Elem], depth: int, counters: dict) -> None:
        if self.count >= ELEMENT_LIMIT or depth > MAX_DEPTH:
            self.truncated = True
            return
        start = next((c for c in node.children if c.type in ("start_tag", "self_closing_tag")), None)
        if start is None:                                            # stray end tag etc.
            for ch in node.children:
                self.visit(ch, parent, depth, counters)
            return
        name_node = next((c for c in start.children if c.type == "tag_name"), None)
        if name_node is None:
            return
        tag = self.text(name_node).lower()
        attrs, raw_attrs, handlers = self.attributes(start)
        self.count += 1
        idx = counters[tag] = counters.get(tag, 0) + 1
        base = parent.sym.qualified_name if parent else ""
        qualified = f"{base}/{tag}[{idx}]"
        ident = attrs.get("id")
        classes = attrs.get("class", "").split() if attrs.get("class") else []
        classes = list(dict.fromkeys(classes))
        data = {k: v for k, v in attrs.items() if k.startswith("data-")}
        label = tag + (f"#{ident}" if ident else "") + "".join(f".{c}" for c in classes[:4])
        stype = ("HTML_FORM" if tag == "form" else "HTML_INPUT" if tag in CONTROLS else
                 "HTML_SCRIPT" if tag == "script" else "HTML_STYLE" if tag == "style" else "HTML_ELEMENT")
        tags = []
        if tag in SEMANTIC:
            tags.append("semantic")
        if _CUSTOM.match(tag):
            tags.append("custom_element")
        if tag in VOID:
            tags.append("void")
        if start.type == "self_closing_tag":
            tags.append("self_closing")
        if handlers:
            tags.append("has_event_handlers")
        if any(has_template_marker(v) for v in attrs.values()):
            tags.append("templated")
        sym = SymbolInfo(
            name=clip(label, 255), symbol_type=stype, start_line=node.start_point.row + 1,
            end_line=node.end_point.row + 1, qualified_name=qualified, parent_name=parent.sym.qualified_name if parent else None,
            symbol_id=f"{self.rel}::{qualified}", signature=clip(self.text(start).strip(), 200), tags=tags,
            attributes={k: v for k, v in dict(
                tag=tag, id=ident, classes=classes, attrs=raw_attrs, data=data, depth=depth,
                column=node.start_point.column, end_column=node.end_point.column,
                semantic=("semantic" in tags) or None, custom_element=("custom_element" in tags) or None,
                void=("void" in tags) or None, self_closing=("self_closing" in tags) or None,
                role=attrs.get("role"), handlers=handlers or None).items() if v not in (None, [], {}, "")})
        el = _Elem(sym, tag, attrs, parent)
        if parent:
            parent.children.append(el)
            parent.sym.children.append(sym)
        else:
            self.roots.append(el)
        self.all.append(el)

        self.attribute_references(el, start, attrs)
        self.describe(el, tag, attrs, node)

        if tag == "script":
            self.script(el, node, attrs)
        elif tag == "style":
            self.style(el, node, attrs)
        else:
            leaf = not any(c.type in ("element", "script_element", "style_element") for c in node.children)
            if tag in _TEXT_TAGS or tag in CONTROLS or leaf:
                t = self.short_text(node)
                if t:
                    sym.attributes["text"] = t
            child_counters: dict = {}
            for ch in node.children:
                if ch is start:
                    continue
                self.visit(ch, el, depth + 1, child_counters)

    # ------------------------------------------------------------------ attributes
    def attributes(self, start: Node) -> tuple[dict, dict, list]:
        """(decoded lower-case attrs, clipped raw attrs for storage, inline handlers [(event, code, node)])."""
        attrs: dict[str, str] = {}
        stored: dict[str, str] = {}
        handlers: list[dict] = []
        for a in start.children:
            if a.type != "attribute":
                continue
            nm = next((c for c in a.children if c.type == "attribute_name"), None)
            if nm is None:
                continue
            name = self.text(nm).lower()
            val = ""
            vnode = next((c for c in a.children if c.type in ("quoted_attribute_value", "attribute_value")), None)
            if vnode is not None:
                inner = vnode if vnode.type == "attribute_value" else next(
                    (c for c in vnode.children if c.type == "attribute_value"), None)
                val = self.text(inner) if inner is not None else ""
            val = _html.unescape(val)
            attrs.setdefault(name, val)
            if len(stored) < MAX_ATTRS:
                stored.setdefault(name, clip(val, ATTR_CLIP))
            if name.startswith("on") and len(name) > 2 and val.strip():
                handlers.append({"event": name[2:], "code": clip(val.strip(), 200), "line": a.start_point.row + 1})
        return attrs, stored, handlers

    def attribute_node(self, start: Node, name: str) -> Node:
        for a in start.children:
            if a.type == "attribute":
                nm = next((c for c in a.children if c.type == "attribute_name"), None)
                if nm is not None and self.text(nm).lower() == name:
                    return a
        return start

    def attribute_references(self, el: _Elem, start: Node, attrs: dict) -> None:
        tag = el.tag
        at = lambda n: self.attribute_node(start, n)          # noqa: E731

        def url_ref(kind, attr, **extra):
            v = attrs.get(attr)
            if v is None or not v.strip():
                return
            self.ref(kind, v, at(attr), el, **extra)

        if tag == "script" and "src" in attrs:
            url_ref("HTML_SCRIPT_SRC", "src", **{k: True for k in ("async", "defer", "nomodule") if k in attrs},
                    script_type=attrs.get("type") or None, integrity=("integrity" in attrs) or None)
        elif tag == "link" and "href" in attrs:
            rels = attrs.get("rel", "").lower().split()
            if "stylesheet" in rels:
                url_ref("HTML_STYLESHEET_LINK", "href", media=attrs.get("media") or None,
                        alternate=("alternate" in rels) or None, disabled=("disabled" in attrs) or None)
            else:
                url_ref("HTML_LINK_RESOURCE", "href", qualifier=None, rel=" ".join(rels) or None,
                        **{"as": attrs.get("as") or None})
        elif tag == "a" or tag == "area":
            href = attrs.get("href")
            if href is not None and href.strip():
                self.link(el, at("href"), href)
        elif tag == "form" and "action" in attrs:
            url_ref("HTML_FORM_ACTION", "action", method=(attrs.get("method") or "get").lower())
        elif tag in ("button", "input") and "formaction" in attrs:
            url_ref("HTML_FORM_ACTION", "formaction", method=(attrs.get("formmethod") or "").lower() or None)
        elif tag == "base" and attrs.get("href") is not None:
            self.info.attributes["base_href"] = attrs["href"].strip()
        if tag in ("img", "source", "image") and "src" in attrs:
            url_ref("HTML_IMG_SRC", "src")
        elif tag == "input" and attrs.get("type", "").lower() == "image" and "src" in attrs:
            url_ref("HTML_IMG_SRC", "src")
        if tag in ("img", "source") and attrs.get("srcset"):
            for u in self.srcset_urls(attrs["srcset"]):
                self.ref("HTML_IMG_SRC", u, at("srcset"), el, srcset=True)
        if tag in ("video", "audio", "track", "iframe", "embed") and "src" in attrs:
            url_ref("HTML_MEDIA_SRC", "src")
        if tag == "source" and "src" in attrs and el.parent is not None and el.parent.tag in ("video", "audio"):
            pass                                          # already reported as HTML_IMG_SRC above; kind is by markup, kept
        if tag in ("video",) and "poster" in attrs:
            url_ref("HTML_IMG_SRC", "poster")
        if tag == "object" and "data" in attrs:
            url_ref("HTML_MEDIA_SRC", "data")
        if tag == "label" and "for" in attrs and attrs["for"].strip():
            self.ref("HTML_LABEL_FOR", attrs["for"], at("for"), el, dynamic=has_template_marker(attrs["for"]))
        if tag == "output" and attrs.get("for"):
            for tok in attrs["for"].split():
                self.ref("HTML_ID_REF", tok, at("for"), el, qualifier="for")
        for name in _ID_LIST_ATTRS:
            if name in attrs and attrs[name].strip():
                for tok in attrs[name].split():
                    self.ref("HTML_ID_REF", tok, at(name), el, qualifier=name)
        for name in _ID_SINGLE_ATTRS:
            if name in attrs and attrs[name].strip() and tag in CONTROLS | {"label", "fieldset", "object"}:
                self.ref("HTML_ID_REF", attrs[name], at(name), el, qualifier=name)
        if attrs.get("style", "").strip():
            self.style_attribute(el, start, attrs["style"])
        if attrs.get("id", "").strip():
            self.ref("HTML_ID_DECL", attrs["id"], at("id"), el)
        for h in el.sym.attributes.get("handlers", ()):
            code = h["code"]
            m = re.match(r"^\s*(?:return\s+)?([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*)\s*\(", code)
            self.ref("HTML_EVENT_HANDLER", code, start, el, qualifier=h["event"], dynamic=False,
                     callee=m.group(1) if m else None, line=h["line"])

    def style_attribute(self, el: _Elem, start: Node, value: str) -> None:
        from app.services.parser.extractors.css_extractor import style_attribute_references
        node = self.attribute_node(start, "style")
        inner = None
        for c in node.children:
            if c.type == "attribute_value":
                inner = c
            elif c.type == "quoted_attribute_value":
                inner = next((x for x in c.children if x.type == "attribute_value"), None)
        pos = (inner or node).start_point
        style_attribute_references(self.info, self.rel, value, pos.row + 1, pos.column, el.sym.symbol_id)

    def link(self, el: _Elem, node: Node, href: str) -> None:
        kind = classify_url(href)
        if kind == "fragment":
            frag = href.strip()[1:]
            if frag and frag != "top" and not frag.startswith("!"):
                self.ref("HTML_FRAGMENT", frag, node, el)
            return
        path, _q, frag = split_url(href)
        self.ref("HTML_ANCHOR_HREF", href.strip(), node, el, fragment=frag or None)
        if frag and kind == "local" and path:
            self.ref("HTML_FRAGMENT", frag, node, el, qualifier=path)

    @staticmethod
    def srcset_urls(value: str) -> list[str]:
        out = []
        for part in re.split(r",\s+|,(?=\S+\s+\d)|,$", value.strip()):
            tok = part.strip().split()
            if tok:
                out.append(tok[0].rstrip(","))
        return [u for u in out if u]

    # ------------------------------------------------------------------ element specifics
    def describe(self, el: _Elem, tag: str, attrs: dict, node: Node) -> None:
        a = el.sym.attributes
        if tag == "form":
            a.update({k: v for k, v in dict(action=attrs.get("action"), method=(attrs.get("method") or "get").lower(),
                                            enctype=attrs.get("enctype"), name=attrs.get("name")).items() if v})
        elif tag in CONTROLS:
            ctype = attrs.get("type", "text" if tag == "input" else tag).lower() if tag == "input" else tag
            a["control"] = ctype
            for k in ("name", "value", "placeholder", "required", "disabled", "pattern", "min", "max", "maxlength",
                      "autocomplete", "multiple", "checked", "readonly", "form"):
                if k in attrs:
                    a[k] = attrs[k] if attrs[k] != "" else True
            if tag == "button" and "type" not in attrs:
                a["type"] = "submit"
            elif "type" in attrs:
                a["type"] = ctype
            f = el.parent
            while f is not None and f.tag != "form":
                f = f.parent
            if f is not None:
                a["form_qualified_name"] = f.sym.qualified_name
        elif tag == "label" and "for" in attrs:
            a["for"] = attrs["for"]
        elif tag == "title":
            self.info.attributes.setdefault("title", self.short_text(node, 200))
        elif tag == "html" and attrs.get("lang"):
            self.info.attributes["lang"] = attrs["lang"]
        elif tag == "meta" and "charset" in attrs:
            self.info.attributes["charset"] = attrs["charset"]
        elif tag == "meta" and attrs.get("http-equiv", "").lower() == "content-type":
            m = re.search(r"charset=([\w\-]+)", attrs.get("content", ""), re.I)
            if m:
                self.info.attributes.setdefault("charset", m.group(1))
        elif tag == "link":
            a.update({k: v for k, v in dict(rel=attrs.get("rel"), href=attrs.get("href")).items() if v})
        elif tag in ("a", "area") and attrs.get("href"):
            a["href"] = attrs["href"]
        elif tag in ("img", "source", "iframe", "video", "audio", "embed", "track") and attrs.get("src"):
            a["src"] = attrs["src"]

    def short_text(self, node: Node, n: int = 80) -> str:
        parts: list[str] = []
        stack = [node]
        total = 0
        while stack and total < n * 2:
            cur = stack.pop()
            if cur.type == "text":
                t = " ".join(self.text(cur).split())
                if t:
                    parts.append(t)
                    total += len(t)
            elif cur.type not in ("script_element", "style_element", "comment"):
                stack.extend(reversed(cur.children))
        return clip(" ".join(parts), n)

    # ------------------------------------------------------------------ script / style
    def script(self, el: _Elem, node: Node, attrs: dict) -> None:
        stype = attrs.get("type", "").strip().lower()
        raw = next((c for c in node.children if c.type == "raw_text"), None)
        a = el.sym.attributes
        has_src = "src" in attrs
        language = "javascript" if (stype in _JS_TYPES or stype.endswith("javascript")) else "json" if "json" in stype else "other"
        a.update({k: v for k, v in dict(src=attrs.get("src"), script_type=stype or None, language=language,
                                        inline=(not has_src) or None, is_module=(stype == "module") or None).items() if v})
        if raw is None or has_src or not self.text(raw).strip():
            return
        el.sym.tags.append("inline_script")
        a["content_start_line"] = raw.start_point.row + 1
        a["content_start_column"] = raw.start_point.column
        a["content_lines"] = raw.end_point.row - raw.start_point.row + 1
        if language == "javascript":
            self.inline_script_declarations(el, self.text(raw), raw.start_point.row, raw.start_point.column)

    def inline_script_declarations(self, el: _Elem, code: str, line_offset: int, col_offset: int) -> None:
        """Declarations of an inline classic/module script become children of the <script> entity (calls and imports of an
        inline script are not extracted: nothing resolves them). Lines are shifted to document lines."""
        from app.services.parser.extractors.javascript_extractor import JavaScriptExtractor
        try:
            sub = JavaScriptExtractor().extract_source(code, f"{self.rel}#inline")
        except Exception:                                            # noqa: BLE001
            el.sym.attributes["inline_parse_error"] = "inline JavaScript could not be parsed"
            return
        if sub.parse_error:
            el.sym.attributes["inline_parse_error"] = clip(sub.parse_error, 200)
        for s in sub.symbols:
            self.adopt(s, el.sym, line_offset)
        names = [v.name for v in sub.global_variables if v.scope == "GLOBAL"]
        if names:
            el.sym.attributes["inline_globals"] = names[:100]
        self.inline_script_references(el, sub, code, line_offset, col_offset)

    def inline_script_references(self, el: _Elem, sub: FileInfo, code: str, line_offset: int, col_offset: int) -> None:
        """DOM lookups and class operations of an inline script, owned by the <script> entity, at document positions."""
        from app.services.parser.extractors.crosslang import js_facts
        js_facts.extract(sub, code)
        for r in sub.references:
            if r.kind not in ("JS_DOM_ID", "JS_DOM_QUERY", "JS_CLASSLIST"):
                continue
            r.owner = el.sym.symbol_id
            if r.start_line == 1:
                r.column += col_offset
            r.start_line += line_offset
            r.end_line += line_offset
            self.info.references.append(r)

    def adopt(self, s: SymbolInfo, parent: SymbolInfo, dl: int) -> None:
        """Re-home a top-level symbol of an inline script under the <script> entity, then fix up its descendants in place
        (they are already children of `s`: attaching them again would grow the list being walked)."""
        self.rehome(s, parent, dl)
        parent.children.append(s)

    def rehome(self, s: SymbolInfo, parent: SymbolInfo, dl: int) -> None:
        s.start_line += dl
        s.end_line += dl
        if s.decorated_start_line:
            s.decorated_start_line += dl
        s.calls = []
        s.variables = []
        s.instance_attributes = []
        s.free_names, s.free_name_kinds, s.free_name_candidates = [], {}, {}
        s.parent_name = parent.qualified_name
        s.qualified_name = f"{parent.qualified_name}>{s.qualified_name}"
        s.symbol_id = f"{self.rel}::{s.qualified_name}#{s.definition_index}"
        s.attributes = dict(s.attributes, inline_script=True)
        for c in s.children:
            self.rehome(c, s, dl)

    def style(self, el: _Elem, node: Node, attrs: dict) -> None:
        raw = next((c for c in node.children if c.type == "raw_text"), None)
        a = el.sym.attributes
        a.update({k: v for k, v in dict(media=attrs.get("media"), style_type=attrs.get("type")).items() if v})
        if raw is None or not self.text(raw).strip():
            return
        el.sym.tags.append("inline_style")
        a["content_start_line"] = raw.start_point.row + 1
        a["content_start_column"] = raw.start_point.column
        a["content_lines"] = raw.end_point.row - raw.start_point.row + 1
        self.embedded_css(el, self.text(raw), raw.start_point.row, raw.start_point.column)

    def embedded_css(self, el: _Elem, css: str, line_offset: int, col_offset: int) -> None:
        """The CSS of a <style> block: its rules become children of the <style> entity, located in the document."""
        from app.services.parser.extractors.css_extractor import CssBuilder
        builder = CssBuilder(css, self.rel, self.info, line_offset=line_offset, col_offset=col_offset,
                             qn_prefix=el.sym.qualified_name, owner=el.sym.symbol_id, embedded=True)
        el.sym.children.extend(builder.build())
        builder.finish()

    # ------------------------------------------------------------------ post passes
    def post_labels(self) -> None:
        """A <label> without `for` that wraps a labelable control labels the first one (implicit association)."""
        for el in self.all:
            if el.tag != "label" or el.attrs.get("for", "").strip():
                continue
            target = self.first_labelable(el)
            if target is not None:
                self.info.references.append(ReferenceInfo(
                    kind="HTML_LABEL_FOR", name="", start_line=el.sym.start_line, end_line=el.sym.start_line,
                    column=el.sym.attributes.get("column", 0), owner=el.sym.symbol_id, qualifier="implicit",
                    attributes={"implicit": True, "target_qualified_name": target.sym.qualified_name}))

    def first_labelable(self, el: _Elem) -> Optional[_Elem]:
        for ch in el.children:
            if ch.tag in LABELABLE and not (ch.tag == "input" and ch.attrs.get("type", "").lower() == "hidden"):
                return ch
            found = self.first_labelable(ch)
            if found is not None:
                return found
        return None

    def file_attributes(self, root: Node) -> None:
        at = self.info.attributes
        at["element_count"] = self.count
        engine = template_engine_of(self.source)
        if engine:
            at["template_engine"] = engine
        if self.truncated:
            at["truncated"] = True
        ids = [e.attrs["id"] for e in self.all if e.attrs.get("id")]
        if ids:
            at["id_count"] = len(ids)
        self.info.docstring = None
