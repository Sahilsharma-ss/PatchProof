"""
CSS extractor (tree-sitter-css for the block structure; selectors, preludes and values are parsed by css_selectors.py and
css_values.py because the grammar leaves modern at-rule preludes in ERROR nodes). Handles .css files and, through `CssBuilder`,
the `<style>` blocks and `style=""` attributes of HTML documents.

Entities (`SymbolInfo.symbol_type`), nested like the stylesheet (rules inside at-rules, nested rules inside rules):
  CSS_RULE            a style rule. name = selector list; attributes: selectors (texts), declarations [{p, v, i, l}] (clipped,
                      `declaration_count` is the real number), conditions (enclosing @media/@supports/@container/@scope),
                      layer (cascade layer path), order (source order, for the cascade), nested, depth
  CSS_SELECTOR        one selector of a rule's list: attributes from css_selectors (compounds, specificity [a,b,c], pseudo_elements,
                      nesting) plus `scope` (the parent rule's selectors, for nested rules) and `order`
  CSS_AT_RULE         @media / @supports / @container / @scope / @page / @starting-style / ... (name, prelude, condition)
  CSS_LAYER           `@layer a, b;` (one entity per name, statement=True) or `@layer a { ... }` (a block)
  CSS_KEYFRAMES       @keyframes name (frames, animated properties)
  CSS_FONT_FACE       @font-face (family, weight, style, display, src entries)
  CSS_CUSTOM_PROPERTY a `--name: value` declaration (child of its rule) or an `@property` registration

References (kinds in app/resolution/reference_kinds.py): CSS_IMPORT, CSS_URL, CSS_FONT_SRC, CSS_VAR_USE (owner = the rule or
custom property that uses it; qualifier = the property), CSS_ANIMATION_NAME, CSS_FONT_FAMILY_USE, CSS_COMPOSES. A `var()` in
a custom property's value is owned by that custom property, so chains can be followed.

File attributes: charset, rule_count, custom_property_count, has_errors. Source locations are lines (1-based) and byte columns;
for an embedded block they are document locations.

Not modelled: preprocessor syntax (SCSS/Less mixins and `//` comments are not CSS), `@import` inside `@layer` blocks of
other files, computed values. A syntax the grammar cannot place leaves the file PARTIAL, with the lines of the errors.
"""
from __future__ import annotations

import bisect
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import tree_sitter_css as _tscss
from tree_sitter import Language, Node, Parser

from app.services.parser.extractors import css_values
from app.services.parser.extractors.base_extractor import BaseExtractor
from app.services.parser.extractors.css_selectors import (parse_selector_list, selector_parts_summary, split_top_level)
from app.services.parser.extractors.web_common import classify_url, clip, has_template_marker
from app.services.parser.models.parser_models import FileInfo, ReferenceInfo, SymbolInfo

MAX_DECLARATIONS = 150
MAX_RULES = 40_000
MAX_NESTING = 24

_PARSER: Optional[Parser] = None
_CONDITIONAL = {"media", "supports", "container", "scope", "starting-style", "document"}


def mask_unquoted_urls(data: bytes) -> bytes:
    """
    tree-sitter-css reports a syntax error for an unquoted `url(../img/a.png)` (very common CSS). The parser is given a copy in which
    the interior of every unquoted url(...) is replaced by letters of the same length, so every byte offset, line and column is the
    same as in the original, which is what all text is read from.
    """
    out = bytearray(data)
    n, i = len(data), 0
    while i < n:
        c = data[i]
        if c in (0x22, 0x27):                                   # string: skip
            q = c
            i += 1
            while i < n and data[i] != q:
                i += 2 if data[i] == 0x5C else 1
            i += 1
            continue
        if data.startswith(b"/*", i):
            end = data.find(b"*/", i + 2)
            i = n if end < 0 else end + 2
            continue
        if c in (0x75, 0x55) and data[i:i + 4].lower() == b"url(" and (i == 0 or not (chr(data[i - 1]).isalnum() or data[i - 1] in b"-_")):
            j = i + 4
            while j < n and data[j] in b" \t\r\n":
                j += 1
            if j < n and data[j] not in (0x22, 0x27):          # unquoted
                k = j
                while k < n and data[k] != 0x29:
                    if data[k] == 0x5C:
                        k += 1
                    k += 1
                for m in range(j, min(k, n)):
                    if data[m] not in b"\r\n":
                        out[m] = 0x61
                i = k + 1
                continue
            i = j
            continue
        i += 1
    return bytes(out)


def _parser() -> Parser:
    global _PARSER
    if _PARSER is None:
        _PARSER = Parser(Language(_tscss.language()))
    return _PARSER


@dataclass(frozen=True)
class _Ctx:
    conditions: tuple = ()
    layer: Optional[str] = None
    rule: Optional[SymbolInfo] = None                 # nearest enclosing style rule (nesting)
    rule_selectors: tuple = ()                        # that rule's effective selectors (parsed)
    depth: int = 0


class CssExtractor(BaseExtractor):
    language = "css"
    extensions = (".css",)

    def extract_source(self, source: str, file_path: str | Path = "<string>", encoding: str = "utf-8") -> FileInfo:
        path = Path(file_path)
        info = self._new_file_info(path, source, encoding)
        try:
            builder = CssBuilder(source, info.relative_path, info)
            info.symbols = builder.build()
            builder.finish()
        except Exception as exc:                                    # an extractor bug must not stop a scan
            if self.raise_on_error:
                raise
            return self._failure(path, f"{type(exc).__name__}: {exc}")
        return info


class CssBuilder:
    """
    Builds the entities and references of one piece of CSS. `line_offset` / `col_offset` place an embedded block in its document;
    `qn_prefix` keeps qualified names unique within the file; references are appended to `info.references`.
    """

    def __init__(self, source: str, rel: str, info: FileInfo, *, line_offset: int = 0, col_offset: int = 0,
                 qn_prefix: str = "", owner: Optional[str] = None, embedded: bool = False):
        self.source, self.rel, self.info = source, rel, info
        self.data = source.encode("utf-8", errors="replace")
        self.line_offset, self.col_offset, self.prefix, self.default_owner = line_offset, col_offset, qn_prefix, owner
        self.embedded = embedded
        self.starts = [0] + [i + 1 for i, b in enumerate(self.data) if b == 10]
        self.order = 0
        self.rules = 0
        self.customs = 0
        self.truncated = False
        self.errors: list[int] = []
        self.root: Optional[Node] = None

    # ------------------------------------------------------------------ positions and text
    def text(self, node: Node) -> str:
        return self.data[node.start_byte:node.end_byte].decode("utf-8", errors="replace")

    def slice(self, a: int, b: int) -> str:
        return self.data[a:b].decode("utf-8", errors="replace")

    def point(self, byte: int) -> tuple[int, int]:
        row = bisect.bisect_right(self.starts, byte) - 1
        col = byte - self.starts[row]
        return row + 1 + self.line_offset, col + (self.col_offset if row == 0 else 0)

    def node_start(self, node: Node) -> tuple[int, int]:
        r = node.start_point
        return r.row + 1 + self.line_offset, r.column + (self.col_offset if r.row == 0 else 0)

    def node_end(self, node: Node) -> tuple[int, int]:
        r = node.end_point
        return r.row + 1 + self.line_offset, r.column + (self.col_offset if r.row == 0 else 0)

    # ------------------------------------------------------------------ driver
    def build(self) -> list[SymbolInfo]:
        tree = _parser().parse(mask_unquoted_urls(self.data))
        self.root = tree.root_node
        out: list[SymbolInfo] = []
        self.items(self.root, _Ctx(), out, None)
        if self.root.has_error:
            self.errors = self.error_lines(self.root)
        return out

    def finish(self) -> None:
        at = self.info.attributes
        at["rule_count"] = at.get("rule_count", 0) + self.rules
        at["custom_property_count"] = at.get("custom_property_count", 0) + self.customs
        msgs = []
        if self.errors:
            at["has_errors"] = True
            msgs.append(f"syntax the grammar could not place near line(s) {', '.join(map(str, self.errors[:10]))}"
                        f"{' ...' if len(self.errors) > 10 else ''}; the rest of the stylesheet is kept")
        if self.truncated:
            at["truncated"] = True
            msgs.append(f"more than {MAX_RULES} rules or nested deeper than {MAX_NESTING} levels; the rest is not extracted")
        if msgs:
            self.info.parse_error = "; ".join(filter(None, [self.info.parse_error, *msgs]))

    def error_lines(self, root: Node) -> list[int]:
        out: list[int] = []
        stack = [(root, None)]
        while stack and len(out) < 50:
            n, parent = stack.pop()
            if n.type == "ERROR" or n.is_missing:
                # tree-sitter-css leaves valid modern preludes (`layer(x)`, container names) in ERROR nodes: not errors
                if parent is not None and parent.type in ("import_statement", "at_rule", "media_statement", "supports_statement",
                                                          "keyframes_statement"):
                    continue
                out.append(n.start_point.row + 1 + self.line_offset)
            elif n.has_error:
                stack.extend((c, n) for c in reversed(n.children))
        return sorted(set(out))

    # ------------------------------------------------------------------ symbols
    def symbol(self, name: str, stype: str, node: Node, parent: Optional[SymbolInfo], label: str, attributes: dict,
               tags: Optional[list] = None) -> SymbolInfo:
        line, col = self.node_start(node)
        eline, ecol = self.node_end(node)
        base = parent.qualified_name if parent is not None else self.prefix
        qn = f"{base}/{label}@{line}:{col}"
        sym = SymbolInfo(name=clip(name, 255), symbol_type=stype, start_line=line, end_line=eline, qualified_name=qn,
                         parent_name=parent.qualified_name if parent is not None else (self.prefix or None),
                         symbol_id=f"{self.rel}::{qn}", tags=tags or [],
                         attributes={k: v for k, v in dict(attributes, column=col, end_column=ecol).items()
                                     if v not in (None, [], {}, "")})
        return sym

    def ref(self, kind: str, name: str, byte: int, owner: Optional[SymbolInfo], qualifier: Optional[str] = None,
            dynamic: Optional[bool] = None, **attributes) -> None:
        line, col = self.point(byte)
        self.info.references.append(ReferenceInfo(
            kind=kind, name=name, start_line=line, end_line=line, column=col,
            owner=owner.symbol_id if owner is not None else self.default_owner, qualifier=qualifier,
            dynamic=has_template_marker(name) if dynamic is None else dynamic, attributes=attributes))

    # ------------------------------------------------------------------ statements
    def items(self, node: Node, ctx: _Ctx, out: list[SymbolInfo], parent: Optional[SymbolInfo]) -> None:
        for ch in node.children:
            self.item(ch, ctx, out, parent)

    def item(self, ch: Node, ctx: _Ctx, out: list[SymbolInfo], parent: Optional[SymbolInfo]) -> None:
        t = ch.type
        if self.rules >= MAX_RULES or ctx.depth > MAX_NESTING:
            if t in ("rule_set", "media_statement", "supports_statement", "at_rule", "keyframes_statement"):
                self.truncated = True
            return
        if t == "rule_set":
            self.rule(ch, ctx, out, parent)
        elif t == "import_statement":
            self.import_statement(ch, ctx)
        elif t == "charset_statement":
            m = next((c for c in ch.children if c.type == "string_value"), None)
            if m is not None and not self.embedded:
                self.info.attributes["charset"] = self.text(m).strip("\"'")
        elif t == "media_statement":
            self.at_rule(ch, "media", ctx, out, parent)
        elif t == "supports_statement":
            self.at_rule(ch, "supports", ctx, out, parent)
        elif t == "keyframes_statement":
            self.keyframes(ch, ctx, out, parent)
        elif t == "at_rule":
            kw = next((c for c in ch.children if c.type == "at_keyword"), None)
            self.at_rule(ch, self.text(kw).lstrip("@").lower() if kw is not None else "", ctx, out, parent)
        elif t == "declaration" and parent is not None:
            self.declaration(ch, parent, ctx)
        elif t == "ERROR":
            self.items(ch, ctx, out, parent)

    def prelude(self, node: Node, keyword_end: int) -> str:
        end = node.end_byte
        for c in node.children:
            if c.type in ("block", "keyframe_block_list"):
                end = c.start_byte
                break
            if c.type == ";":
                end = c.start_byte
                break
        return self.slice(keyword_end, end).strip()

    # ------------------------------------------------------------------ @import
    def import_statement(self, node: Node, ctx: _Ctx) -> None:
        kw = node.children[0]
        prelude = self.prelude(node, kw.end_byte)
        target, rest = _import_target(prelude)
        if not target:
            return
        layer, supports, media = _import_modifiers(rest)
        found = self.data.find(target.encode("utf-8"), kw.end_byte, node.end_byte)
        byte = found if found >= 0 else node.start_byte
        self.ref("CSS_IMPORT", target, byte, None, layer=layer, supports=supports, media=media,
                 conditions=[c for c in ctx.conditions] or None)

    # ------------------------------------------------------------------ at-rules
    def at_rule(self, node: Node, name: str, ctx: _Ctx, out: list[SymbolInfo], parent: Optional[SymbolInfo]) -> None:
        kw = next((c for c in node.children if c.type in ("at_keyword", "@media", "@supports")), node.children[0])
        prelude = self.prelude(node, kw.end_byte)
        block = next((c for c in node.children if c.type == "block"), None)
        if name == "font-face":
            return self.font_face(node, block, ctx, out, parent)
        if name == "property":
            return self.property_rule(node, block, prelude, ctx, out, parent)
        if name == "layer":
            return self.layer(node, block, prelude, ctx, out, parent)
        self.order += 1
        cond = {"type": name, "text": clip(" ".join(prelude.split()), 300)} if name in _CONDITIONAL else None
        sym = self.symbol(f"@{name} {prelude}".strip(), "CSS_AT_RULE", node, parent, f"@{name}",
                          dict(name=name, prelude=clip(prelude, 500), condition=cond is not None or None, order=self.order,
                               conditions=list(ctx.conditions) or None, layer=ctx.layer))
        (out if parent is None else parent.children).append(sym)
        if block is None:
            return
        inner = _Ctx(ctx.conditions + ((cond,) if cond else ()), ctx.layer, ctx.rule, ctx.rule_selectors, ctx.depth + 1)
        self.block(block, inner, ctx.rule or sym, sym)

    def block(self, block: Node, ctx: _Ctx, owner: SymbolInfo, parent: SymbolInfo) -> None:
        """The content of an at-rule or rule block: declarations belong to `owner`, rules and at-rules nest in `parent`."""
        for ch in block.children:
            if ch.type == "declaration":
                self.declaration(ch, owner, ctx)
            else:
                self.item(ch, ctx, parent.children, parent)

    def layer(self, node, block, prelude, ctx, out, parent) -> None:
        names = [n.strip() for n in prelude.split(",") if n.strip()]
        self.order += 1
        if block is None:                                              # `@layer a, b;` declares the order
            for i, n in enumerate(names):
                full = f"{ctx.layer}.{n}" if ctx.layer else n
                sym = self.symbol(f"@layer {full}", "CSS_LAYER", node, parent, f"@layer-{n}",
                                  dict(layer=full, statement=True, position=i, order=self.order, of=len(names)))
                (out if parent is None else parent.children).append(sym)
            return
        name = names[0] if names else f"<anonymous@{self.node_start(node)[0]}>"
        full = f"{ctx.layer}.{name}" if ctx.layer else name
        sym = self.symbol(f"@layer {full}", "CSS_LAYER", node, parent, f"@layer-{name}",
                          dict(layer=full, statement=False, order=self.order))
        (out if parent is None else parent.children).append(sym)
        self.block(block, _Ctx(ctx.conditions, full, ctx.rule, ctx.rule_selectors, ctx.depth + 1), sym, sym)

    def keyframes(self, node: Node, ctx: _Ctx, out, parent) -> None:
        name_node = next((c for c in node.children if c.type == "keyframes_name"), None)
        name = self.text(name_node).strip().strip("\"'") if name_node is not None else ""
        kw = node.children[0]
        self.order += 1
        frames: list[str] = []
        props: set[str] = set()
        lst = next((c for c in node.children if c.type == "keyframe_block_list"), None)
        sym = self.symbol(f"@keyframes {name}", "CSS_KEYFRAMES", node, parent, f"@keyframes-{name}",
                          dict(animation=name, order=self.order, conditions=list(ctx.conditions) or None, layer=ctx.layer,
                               vendor_prefix=(self.text(kw).lstrip("@").split("keyframes")[0].strip("-") or None)))
        if lst is not None:
            for kb in lst.children:
                if kb.type != "keyframe_block":
                    continue
                blk = next((c for c in kb.children if c.type == "block"), None)
                frames.append(" ".join(self.slice(kb.start_byte, blk.start_byte if blk is not None else kb.end_byte).split()))
                if blk is not None:
                    for d in blk.children:
                        if d.type == "declaration":
                            pn = next((c for c in d.children if c.type == "property_name"), None)
                            if pn is not None:
                                props.add(self.text(pn).lower())
                            self.declaration(d, sym, ctx, record=False)
        sym.attributes.update({k: v for k, v in dict(frames=frames, properties=sorted(props)).items() if v})
        (out if parent is None else parent.children).append(sym)

    def font_face(self, node, block, ctx, out, parent) -> None:
        self.order += 1
        sym = self.symbol("@font-face", "CSS_FONT_FACE", node, parent, "@font-face",
                          dict(order=self.order, conditions=list(ctx.conditions) or None, layer=ctx.layer))
        (out if parent is None else parent.children).append(sym)
        if block is None:
            return
        for d in block.children:
            if d.type != "declaration":
                continue
            prop, value, _, _ = self.decl_parts(d)
            a = sym.attributes
            if prop == "font-family":
                a["family"] = value.strip().strip("\"'")
                sym.name = clip(f"@font-face {a['family']}", 255)
            elif prop in ("font-weight", "font-style", "font-display", "unicode-range", "font-stretch"):
                a[prop.replace("-", "_")] = clip(value, 200)
            elif prop == "src":
                a["src"] = css_values.src_entries(value)[:20]
            self.declaration(d, sym, ctx, record=False, font_face=True)

    def property_rule(self, node, block, prelude, ctx, out, parent) -> None:
        name = prelude.strip()
        if not name.startswith("--"):
            return
        self.customs += 1
        self.order += 1
        sym = self.symbol(name, "CSS_CUSTOM_PROPERTY", node, parent, f"@property-{name}",
                          dict(property=name, registered=True, order=self.order, layer=ctx.layer))
        (out if parent is None else parent.children).append(sym)
        if block is not None:
            for d in block.children:
                if d.type == "declaration":
                    prop, value, _, _ = self.decl_parts(d)
                    if prop in ("syntax", "inherits", "initial-value"):
                        sym.attributes[prop.replace("-", "_")] = clip(value.strip().strip("\"'"), 200)

    # ------------------------------------------------------------------ rules
    def rule(self, node: Node, ctx: _Ctx, out: list[SymbolInfo], parent: Optional[SymbolInfo]) -> None:
        sel_node = next((c for c in node.children if c.type == "selectors"), None)
        block = next((c for c in node.children if c.type == "block"), None)
        sel_text = self.text(sel_node).strip() if sel_node is not None else ""
        self.rules += 1
        self.order += 1
        parsed = parse_selector_list(sel_text)
        nested = ctx.rule is not None
        for s in parsed:
            if nested and not s.get("invalid"):
                self.apply_scope(s, ctx)
        rule = self.symbol(" ".join(sel_text.split()), "CSS_RULE", node, parent if parent is not None else None, "rule",
                           dict(selectors=[s["text"] for s in parsed], conditions=list(ctx.conditions) or None, layer=ctx.layer,
                                order=self.order, nested=nested or None, depth=ctx.depth or None,
                                invalid_selectors=[s["text"] for s in parsed if s.get("invalid")] or None))
        (out if parent is None else parent.children).append(rule)
        for i, s in enumerate(parsed):
            self.order += 1
            ssym = self.symbol(s["text"], "CSS_SELECTOR", sel_node if sel_node is not None else node, rule, f"sel{i}",
                               {**{k: v for k, v in s.items() if k not in ("text",)}, "text": s["text"], "index": i,
                                "order": self.order, "parts": selector_parts_summary(s)})
            ssym.start_line, ssym.end_line = rule.start_line, rule.start_line
            ssym.attributes["column"] = rule.attributes.get("column", 0)
            rule.children.append(ssym)
        if block is None:
            return
        inner = _Ctx(ctx.conditions, ctx.layer, rule, tuple(parsed), ctx.depth + 1)
        self.block(block, inner, rule, rule)
        decls = rule.attributes.get("declarations")
        if decls is not None:
            rule.attributes["declaration_count"] = rule.attributes.pop("_declaration_total", len(decls))
        rule.attributes.pop("_declaration_total", None)

    def apply_scope(self, sel: dict, ctx: _Ctx) -> None:
        """A nested selector depends on its parent rule: `&` stands for it (as :is()), otherwise it is a descendant of it."""
        parents = [p for p in ctx.rule_selectors if not p.get("invalid")][:8]
        sel["scope"] = parents
        sel["scope_mode"] = "amp" if sel.get("nesting") and any(c["amp"] for c in sel["compounds"]) else "descendant"
        best = max((p["specificity"] for p in parents), default=[0, 0, 0])
        sel["specificity"] = [sel["specificity"][i] + best[i] for i in range(3)]
        sel["nesting"] = True

    # ------------------------------------------------------------------ declarations
    def decl_parts(self, node: Node) -> tuple[str, str, bool, int]:
        """(property, value text, important, byte offset of the value text)."""
        pn = next((c for c in node.children if c.type == "property_name"), None)
        colon = next((c for c in node.children if c.type == ":"), None)
        if pn is None or colon is None:
            return "", "", False, node.start_byte
        prop = self.text(pn).strip()
        prop = prop if prop.startswith("--") else prop.lower()
        imp = next((c for c in node.children if c.type == "important"), None)
        semi = next((c for c in node.children if c.type == ";"), None)
        end = imp.start_byte if imp is not None else semi.start_byte if semi is not None else node.end_byte
        raw = self.slice(colon.end_byte, end)
        return prop, raw.strip(), imp is not None, colon.end_byte + (len(raw.encode()) - len(raw.lstrip().encode()))

    def declaration(self, node: Node, owner: SymbolInfo, ctx: _Ctx, *, record: bool = True, font_face: bool = False) -> None:
        prop, value, important, vbyte = self.decl_parts(node)
        if not prop:
            return
        line, _ = self.node_start(node)
        target = owner
        if record and owner.symbol_type == "CSS_RULE":
            a = owner.attributes
            decls = a.setdefault("declarations", [])
            a["_declaration_total"] = a.get("_declaration_total", 0) + 1
            if len(decls) < MAX_DECLARATIONS:
                decls.append({k: v for k, v in {"p": prop, "v": clip(value, 200), "i": important or None, "l": line}.items() if v})
        if prop.startswith("--") and owner.symbol_type in ("CSS_RULE", "CSS_AT_RULE"):
            self.customs += 1
            cp = self.symbol(prop, "CSS_CUSTOM_PROPERTY", node, owner, f"prop-{prop}",
                             dict(property=prop, value=clip(value, 300), important=important or None, order=self.order,
                                  selectors=owner.attributes.get("selectors"), conditions=list(ctx.conditions) or None,
                                  layer=ctx.layer))
            owner.children.append(cp)
            target = cp
        self.value_references(prop, value, vbyte, target, font_face=font_face)

    def value_references(self, prop: str, value: str, vbyte: int, owner: SymbolInfo, *, font_face: bool = False) -> None:
        if not value:
            return

        def at(offset: int) -> int:
            return vbyte + len(value[:offset].encode("utf-8"))

        for u in css_values.var_uses(value):
            self.ref("CSS_VAR_USE", u.name, at(u.offset), owner, qualifier=prop, dynamic=False,
                     has_fallback=u.fallback is not None or None, fallback=clip(u.fallback, 80) if u.fallback else None)
        in_font_src = font_face and prop == "src"
        for u in css_values.urls(value):
            target = u.url.strip()
            kind = classify_url(target)
            if kind in ("empty", "fragment"):
                continue                                              # url(#svg-id) names an element of an SVG, not a resource
            name = target if not target.lower().startswith("data:") else target[:48]
            fmt = next((e.get("format") for e in css_values.src_entries(value) if e.get("url") == target), None) if in_font_src else None
            self.ref("CSS_FONT_SRC" if in_font_src else "CSS_URL", name, at(u.offset), owner, qualifier=prop,
                     dynamic=(kind == "dynamic"), format=fmt, via=u.function if u.function != "url" else None)
        if prop in ("animation", "animation-name"):
            names, dyn = css_values.animation_names(prop, value)
            for n, off in names:
                self.ref("CSS_ANIMATION_NAME", n, at(off), owner, qualifier=prop, dynamic=False)
            for off in dyn:
                self.ref("CSS_ANIMATION_NAME", "", at(off), owner, qualifier=prop, dynamic=True, reason="function_in_layer")
        elif prop == "font-family" and not font_face:
            for fam, off, quoted in css_values.font_families(value):
                self.ref("CSS_FONT_FAMILY_USE", fam, at(off), owner, qualifier=prop, dynamic=False, quoted=quoted or None)
        elif prop == "composes":
            head, _, src = value.rpartition(" from ")
            if head:
                names = head.split()
                target = src.strip().strip("\"'")
                if target != "global":
                    self.ref("CSS_COMPOSES", target, at(len(head) + 6), owner, qualifier=prop, dynamic=False, classes=names)


# ---------------------------------------------------------------------------- helpers

def _import_target(prelude: str) -> tuple[str, str]:
    """`url("a.css") layer(x) screen` -> ("a.css", 'layer(x) screen'); `"a.css" print` -> ("a.css", 'print')."""
    p = prelude.strip()
    if not p:
        return "", ""
    if p[0] in "\"'":
        end = css_values._skip_string(p, 0)
        return css_values._unquote(p[:end]), p[end:].strip()
    if p.lower().startswith("url("):
        end = css_values._matching_paren(p, 3)
        return css_values._unquote(p[4:end]), p[end + 1:].strip()
    return "", ""


def _import_modifiers(rest: str) -> tuple[Optional[str], Optional[str], Optional[str]]:
    layer = supports = None
    media_parts = []
    i = 0
    while i < len(rest):
        if rest[i].isspace():
            i += 1
            continue
        low = rest[i:].lower()
        if low.startswith("layer(") or low.startswith("layer ") or low == "layer" or low.startswith("layer,"):
            if low.startswith("layer("):
                end = css_values._matching_paren(rest, i + 5)
                layer = rest[i + 6:end].strip()
                i = end + 1
            else:
                layer = ""
                i += 5
            continue
        if low.startswith("supports("):
            end = css_values._matching_paren(rest, i + 8)
            supports = rest[i + 9:end].strip()
            i = end + 1
            continue
        media_parts.append(rest[i:].strip())
        break
    media = " ".join(media_parts) or None
    return layer, supports, media


def style_attribute_references(info: FileInfo, rel: str, text: str, line: int, col: int, owner_symbol_id: str) -> None:
    """
    References (var(), url(), animation names, font families) of an inline `style=""` attribute, owned by its element. `line` /
    `col` are the document position of the first character of the attribute VALUE (1-based line, byte column).
    """
    before = len(info.references)
    builder = CssBuilder("x{" + text + "}", rel, info, line_offset=line - 1, col_offset=col - 2, embedded=True)
    builder.build()
    for r in info.references[before:]:
        r.owner = owner_symbol_id
