"""
JavaScript call resolution.

A call's callee is a plain dotted chain (`f`, `ns.f`, `Cls.make`, `this.run`, `this.repo.save`, `super.go`) or
`new X(...)` possibly followed by members. The head is bound through the scope rules (scopes.py): a declaration of the
repository, an import (followed to what it denotes by imports.py) or a runtime global. Each further segment is a
member lookup on what the previous one denotes: a module's export, a class's static member, an instance's method, an
external qualified name. Whatever cannot be proven is reported with a reason, never linked by name:

  EXACT      scoping, imports and static class members prove it
  INFERRED   needs a stated assumption: `this` may be a subclass, a local typed by `new X()`, an attribute assigned once
  AMBIGUOUS  finite proven alternatives (conditional definitions, several providers)
  EXTERNAL   a Node core module, a package, or a runtime global
  UNRESOLVED a reason from the shared vocabulary (untyped_receiver, callable_value, rebound, member_not_found, ...)
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Optional

from ..layer import CallFacts, FileFacts, LayerView, SymbolFacts, VariableFacts
from ..outcomes import Outcome, make_resolution
from ..types import Candidate, EvidenceBuilder, Resolution
from .classes import ClassGraph
from .expr import parse_new, split_chain
from .imports import ImportResolver
from .names import GLOBALS
from .scopes import Decl, Scopes

MAX_ALIAS_DEPTH = 4


@dataclass
class Val:
    kind: str                                  # SYMBOL | MODULE | INSTANCE | INSTANCES | EXTERNAL | VALUE | SUPER | DEAD
    candidates: tuple = ()                     # INSTANCES: the classes a value may be an instance of (TypeScript unions)
    symbol: Optional[SymbolFacts] = None       # SYMBOL / INSTANCE (the class) / SUPER (the enclosing class)
    file: Optional[FileFacts] = None           # MODULE
    external: Optional[dict] = None            # EXTERNAL
    outcome: Optional[Outcome] = None          # DEAD: the terminal non-link outcome
    via: str = "scope"
    is_this: bool = False                      # INSTANCE reached through `this` (may be a subclass instance)
    static_this: bool = False                  # SYMBOL/SUPER inside a static method


def dead(kind: str, reason: str, via: str = "scope", candidates: Optional[list[Candidate]] = None) -> Val:
    return Val("DEAD", outcome=Outcome(kind, via, reason=reason, candidates=candidates or []), via=via)


class CallResolver:
    class_graph_cls = ClassGraph

    def __init__(self, view: LayerView, imports: ImportResolver, scopes: Scopes):
        self.view = view
        self.imports = imports
        self.scopes = scopes
        self.classes = self.class_graph_cls(view, self._expression_outcome)
        self._space = "value"
        self._alias_active: set[tuple] = set()

    # ------------------------------------------------------------------ public

    def resolve_all(self, files: Optional[set[uuid.UUID]] = None) -> dict[uuid.UUID, Resolution]:
        order = sorted((c for c in self.view.calls.values() if files is None or c.file_id in files),
                       key=lambda c: (self.view.path_of(c.file_id), c.line or 0, c.extra.get("column", 0), str(c.call_id)))
        return {c.call_id: self.resolve(c) for c in order}

    def resolve(self, call: CallFacts) -> Resolution:
        f = self.view.files[call.file_id]
        owner = self.view.symbols.get(call.source_symbol_id) if call.source_symbol_id else None
        expr = call.callee_expr or call.called_name or ""
        ev = EvidenceBuilder("call").step("call", file=f.path, line=call.line, expr=expr[:120],
                                          inside=owner.qualified_name if owner else None)
        ev.consulted(f.path, f.parse_status)
        val = self._callee(call, expr, f, owner, ev)
        out = self._final(val, call, expr, f, owner, ev)
        return make_resolution(out, ev, links_files=False)

    # ------------------------------------------------------------------ callee value

    def _callee(self, call: CallFacts, expr: str, f: FileFacts, owner: Optional[SymbolFacts], ev: EvidenceBuilder) -> Val:
        special = self._special_callee(call, expr, f, owner, ev)
        if special is not None:
            return special
        new = parse_new(expr)
        if new is not None:
            base = self._chain_value(new.callee, f, owner, ev, frozenset(call.extra.get("lambda_params") or ()))
            val = Val("INSTANCE", symbol=base.symbol, via="new") if base.kind == "SYMBOL" and base.symbol.type == "CLASS" else \
                (base if base.kind == "DEAD" else Val("VALUE", via="new"))
            for seg in (new.rest or []):
                val = self._member(val, seg, ev)
            return val
        if call.call_kind == "DYNAMIC":
            return dead("UNRESOLVED", "dynamic_callee")
        segs = split_chain(expr)
        if segs is None:
            return dead("UNRESOLVED", "untyped_receiver" if call.call_kind == "ATTRIBUTE" else "dynamic_callee")
        return self._chain_value(segs, f, owner, ev, frozenset(call.extra.get("lambda_params") or ()))

    def _special_callee(self, call: CallFacts, expr: str, f: FileFacts, owner: Optional[SymbolFacts], ev: EvidenceBuilder) -> Optional[Val]:
        """Hook: callee shapes a language adds (TypeScript: call results, casts, non-null). JavaScript: none."""
        return None

    def _chain_value(self, segs: list[str], f: FileFacts, owner: Optional[SymbolFacts], ev: EvidenceBuilder,
                     shadow: frozenset = frozenset()) -> Val:
        val = self._head(segs[0], f, owner, ev, shadow)
        for seg in segs[1:]:
            val = self._member(val, seg, ev)
        return val

    # ------------------------------------------------------------------ head of a chain

    def _head(self, name: str, f: FileFacts, owner: Optional[SymbolFacts], ev: EvidenceBuilder,
              shadow: frozenset = frozenset()) -> Val:
        if name in ("this", "super") and "this" not in shadow:
            return self._this(name, owner, ev)
        if name in ("this", "super"):
            ev.step("scope", name=name, via="rebound_by_function_expression")
            return dead("UNRESOLVED", "untyped_receiver")
        if name in shadow:
            ev.step("scope", scope="callback_parameter", name=name)
            return Val("VALUE", via="parameter")
        lk = self.scopes.lookup(name, f, owner, self._space)
        if lk.kind != "NONE" and self._space == "value" and owner is not None and name not in (owner.extra.get("free_names") or ()) \
                and not any(d.level == 0 for d in lk.decls):
            # the extractor binds the name inside this function (e.g. a pattern or catch parameter), but the only
            # declarations the resolver can see are outside it: the outer one is hidden, so it must not be linked
            ev.step("scope", name=name, via="hidden_by_local_binding")
            return Val("VALUE", via="parameter")
        if lk.kind == "NONE":
            return self._free_name(name, f, owner, ev)
        if lk.kind == "REBOUND":
            ev.step("scope", name=name, via="declared_more_than_once", count=len(lk.decls))
            return dead("UNRESOLVED", "rebound")
        if lk.kind == "CONDITIONAL":
            cands = [Candidate(symbol_id=d.symbol.symbol_id, reason="conditional_definition") for d in lk.decls][:10]
            ev.step("scope", name=name, via="conditional_definitions", count=len(lk.decls))
            return dead("AMBIGUOUS", "conditional_definitions", candidates=cands) if len(cands) >= 2 else dead("UNRESOLVED", "rebound")
        return self._decl_value(lk.decl, name, f, owner, ev)

    def _free_name(self, name: str, f: FileFacts, owner: Optional[SymbolFacts], ev: EvidenceBuilder) -> Val:
        if self._space == "type":                       # a type name nobody declares is a library or global type
            return dead("UNRESOLVED", "name_not_found")
        if owner is not None and name not in (owner.extra.get("free_names") or ()):
            # the extractor binds this name inside the function, but no declaration of it is visible to the resolver
            ev.step("scope", name=name, via="local_binding_not_visible")
            return dead("UNRESOLVED", "unsupported_construct")
        if name in GLOBALS:
            ev.step("scope", scope="global", name=name)
            return Val("EXTERNAL", external={"module": "global", "origin": "builtin", "qualname": name, "is_module": False}, via="global")
        ev.step("scope", name=name, via="not_declared")
        return dead("UNRESOLVED", "name_not_found")

    def _decl_value(self, d: Decl, name: str, f: FileFacts, owner: Optional[SymbolFacts], ev: EvidenceBuilder) -> Val:
        if d.kind == "param":
            ev.step("scope", scope="parameter", name=name)
            return self._parameter_value(d.param, name, f, owner, ev)
        if d.kind == "symbol":
            s = d.symbol
            ev.step("scope", scope="module" if d.level == len(self.scopes.chain(owner)) else "function", name=name,
                    symbol=s.qualified_name, line=s.start_line)
            ev.target_key(self.view.path_of(s.file_id), s.qualified_name)
            return Val("SYMBOL", symbol=s, via="module_function" if d.level == len(self.scopes.chain(owner)) else "local_function")
        if d.kind == "import":
            out, sub = self.imports.bound_value(d.imp)
            ev.step("scope", scope="import", name=name, module=d.imp.module, line=d.imp.line)
            ev.merge(sub)
            if out.kind == "UNRESOLVED" or (out.kind == "AMBIGUOUS" and any(c.file_id for c in out.candidates)):
                # the name comes from an import that did not resolve (or only to one of several FILES)
                return dead("UNRESOLVED", "import_unresolved", "import")
            return self._from_outcome(out, "import")
        return self._variable(d.var, name, f, ev)

    def _parameter_value(self, p, name: str, f: FileFacts, owner: Optional[SymbolFacts], ev: EvidenceBuilder) -> Val:
        """Hook: what a parameter denotes. JavaScript has no declared types: an unknown value."""
        return Val("VALUE", via="parameter")

    def _declared_variable(self, v: VariableFacts, name: str, f: FileFacts, ev: EvidenceBuilder) -> Optional[Val]:
        """Hook: a variable whose declared type is known. JavaScript: none."""
        return None

    def _variable(self, v: VariableFacts, name: str, f: FileFacts, ev: EvidenceBuilder) -> Val:
        ev.step("scope", scope="variable", name=name, line=v.line)
        declared = self._declared_variable(v, name, f, ev)
        if declared is not None:
            return declared
        text = (v.value or "").strip()
        const = bool(v.extra.get("is_constant")) and v.kind == "ASSIGN"
        owner = self.view.symbols.get(v.symbol_id) if v.symbol_id else None
        if not const or not text:
            return Val("VALUE", via="variable")
        new = parse_new(text)
        if new is not None and new.rest is None:
            base = self._chain_value(new.callee, f, owner, EvidenceBuilder("tmp"))
            if base.kind == "SYMBOL" and base.symbol.type == "CLASS":
                ev.step("typed", name=name, cls=base.symbol.qualified_name, via="new")
                ev.downgrade("local_instance")
                return Val("INSTANCE", symbol=base.symbol, via="typed_receiver")
            return Val("VALUE", via="variable")
        segs = split_chain(text)
        if segs is not None and segs[0] not in ("this", "super"):
            key = (v.file_id, v.name, v.line)
            if key in self._alias_active or len(self._alias_active) >= MAX_ALIAS_DEPTH:
                return Val("VALUE", via="variable")
            self._alias_active.add(key)
            try:
                sub = EvidenceBuilder("alias")
                val = self._chain_value(segs, f, owner, sub)
            finally:
                self._alias_active.discard(key)
            if val.kind != "VALUE":
                ev.step("alias", name=name, of=text[:60])
                ev.merge(sub)
                return val
        return Val("VALUE", via="variable")

    def _from_outcome(self, out: Outcome, via: str) -> Val:
        if out.kind == "LINK":
            if out.symbol_id is not None:
                return Val("SYMBOL", symbol=self.view.symbols[out.symbol_id], via=via)
            if out.member_kind == "module":
                return Val("MODULE", file=self.view.files[out.file_id], via=via)
            return Val("VALUE", via=via)
        if out.kind == "EXTERNAL":
            return Val("EXTERNAL", external=dict(out.external or {}), via=via)
        return Val("DEAD", outcome=Outcome(out.kind, via, reason=out.reason, candidates=list(out.candidates)), via=via)

    # ------------------------------------------------------------------ this / super

    def _enclosing_class(self, owner: Optional[SymbolFacts]) -> tuple[Optional[SymbolFacts], bool]:
        s = owner
        while s is not None:
            if s.type == "METHOD":
                parent = self.view.symbols.get(s.parent_id) if s.parent_id else None
                return (parent, "static" in s.tags) if parent is not None and parent.type == "CLASS" else (None, False)
            if s.type == "FUNCTION" and "arrow" in s.tags:
                s = self.view.symbols.get(s.parent_id) if s.parent_id else None
                continue
            return None, False
        return None, False

    def _this(self, name: str, owner: Optional[SymbolFacts], ev: EvidenceBuilder) -> Val:
        cls, static = self._enclosing_class(owner)
        if cls is None:
            ev.step("scope", name=name, via="no_enclosing_class")
            return dead("UNRESOLVED", "untyped_receiver")
        ev.step("scope", scope=name, cls=cls.qualified_name)
        if name == "super":
            return Val("SUPER", symbol=cls, via="super_method", static_this=static)
        if static:
            return Val("SYMBOL", symbol=cls, via="this_static", static_this=True)
        return Val("INSTANCE", symbol=cls, via="this_method", is_this=True)

    # ------------------------------------------------------------------ members

    def _member(self, val: Val, name: str, ev: EvidenceBuilder) -> Val:
        k = val.kind
        if k == "DEAD":
            return val
        if k == "EXTERNAL":
            e = dict(val.external)
            e["qualname"] = f"{e.get('qualname', '')}.{name}"
            e["is_module"] = False
            return Val("EXTERNAL", external=e, via=val.via)
        if k == "MODULE":
            sub = EvidenceBuilder("tmp")
            out = self.imports.module_member(val.file, name, sub)
            ev.step("member", module=val.file.path, name=name)
            ev.merge(sub)
            return self._from_outcome(out, "namespace_member")
        if k == "SYMBOL" and val.symbol.type == "CLASS":
            return self._class_member(val.symbol, name, static=True, start=0, ev=ev, via="static_member", val=val)
        if k == "SUPER":
            return self._class_member(val.symbol, name, static=val.static_this, start=1, ev=ev, via="super_method", val=val)
        if k == "INSTANCE":
            return self._class_member(val.symbol, name, static=False, start=0, ev=ev,
                                      via=val.via if val.is_this else "typed_receiver", val=val)
        return dead("UNRESOLVED", "untyped_receiver")

    def _class_member(self, cls: SymbolFacts, name: str, *, static: bool, start: int, ev: EvidenceBuilder, via: str, val: Val) -> Val:
        defining, found, attrs, ch = self.classes.lookup(cls, name, static, start=start)
        ev.step("class_chain", **self.classes.describe(ch))
        if defining is not None:
            if found and attrs:
                return dead("UNRESOLVED", "rebound", via)
            if len(found) == 1:
                m = found[0]
                ev.step("member", cls=defining.qualified_name, name=name, line=m.start_line, static=static or None)
                ev.target_key(self.view.path_of(m.file_id), m.qualified_name)
                if val.is_this or (via == "this_method"):
                    ev.downgrade("this_may_be_a_subclass")
                return Val("SYMBOL", symbol=m, via=via)
            if len(found) > 1:
                return dead("UNRESOLVED", "rebound", via)
            declared = self._declared_attribute(cls, name, static, ev)
            if declared is not None:
                return declared
            # an attribute (this.x = ...) holds a value: typed when it is only ever assigned `new X()`
            typed, caveats = self.classes.attribute_class(cls, name, static, self._resolve_new)
            if typed is not None:
                for c in caveats:
                    ev.downgrade(c)
                ev.step("attribute_type", name=name, cls=typed.qualified_name)
                return Val("INSTANCE", symbol=typed, via="typed_attribute")
            return Val("VALUE", via=via)
        # not defined in the proven part of the chain
        return {"COMPLETE": dead("UNRESOLVED", "member_not_found", via),
                "EXTERNAL": dead("UNRESOLVED", "external_base", via),
                "UNKNOWN": dead("UNRESOLVED", "mro_incomplete", via),
                "INVALID": dead("UNRESOLVED", "cycle", via)}[ch.state]

    def _declared_attribute(self, cls: SymbolFacts, name: str, static: bool, ev: EvidenceBuilder) -> Optional[Val]:
        """Hook: the declared type of an attribute. JavaScript: none."""
        return None

    def _resolve_new(self, text: str, owner: Optional[SymbolFacts]) -> Optional[SymbolFacts]:
        new = parse_new(text)
        if new is None or owner is None:
            return None
        f = self.view.files[owner.file_id]
        base = self._chain_value(new.callee, f, owner, EvidenceBuilder("tmp"))
        return base.symbol if base.kind == "SYMBOL" and base.symbol.type == "CLASS" else None

    # ------------------------------------------------------------------ expressions used by the class graph

    def _expression_outcome(self, text: str, f: FileFacts, owner: Optional[SymbolFacts], ev: EvidenceBuilder) -> Outcome:
        """What a base-class expression denotes (`extends Base`, `extends ns.Base`, `extends React.Component`)."""
        segs = split_chain(text)
        if segs is None or segs[0] in ("this", "super"):
            return Outcome("UNRESOLVED", "base", reason="unsupported_construct")
        val = self._chain_value(segs, f, owner, ev)
        if val.kind == "SYMBOL" and val.symbol.type == "CLASS":
            ev.target_key(self.view.path_of(val.symbol.file_id), val.symbol.qualified_name)
            return Outcome("LINK", val.via, file_id=val.symbol.file_id, symbol_id=val.symbol.symbol_id, member_kind="symbol")
        if val.kind == "EXTERNAL":
            return Outcome("EXTERNAL", "external_base", external=val.external)
        if val.kind == "DEAD":
            return val.outcome
        return Outcome("UNRESOLVED", "base", reason="callable_value")

    # ------------------------------------------------------------------ final classification

    def _final(self, val: Val, call: CallFacts, expr: str, f: FileFacts, owner: Optional[SymbolFacts], ev: EvidenceBuilder) -> Outcome:
        if val.kind == "SUPER":                                   # super(...) in a constructor
            ch = self.classes.chain(val.symbol)
            if call.extra.get("is_super_call") and len(ch.classes) > 1:
                base = ch.classes[1]
                ev.step("super_constructor", cls=ch.classes[0].qualified_name, base=base.qualified_name)
                ev.target_key(self.view.path_of(base.file_id), base.qualified_name)
                return Outcome("LINK", "super_constructor", file_id=base.file_id, symbol_id=base.symbol_id, member_kind="symbol")
            if ch.state == "EXTERNAL":
                b = self.classes.bases(ch.classes[-1])[0].outcome
                return Outcome("EXTERNAL", "external_base", external=dict(b.external or {}))
            return Outcome("UNRESOLVED", "super_constructor", reason={"UNKNOWN": "mro_incomplete", "INVALID": "cycle"}.get(ch.state, "untyped_receiver"))
        if val.kind == "SYMBOL":
            s = val.symbol
            via = "constructor" if call.extra.get("is_constructor") else val.via
            ev.target_key(self.view.path_of(s.file_id), s.qualified_name)
            return Outcome("LINK", via, file_id=s.file_id, symbol_id=s.symbol_id, member_kind="symbol")
        if val.kind == "EXTERNAL":
            if not f.complete and val.via == "global":            # a recovered file may have lost the declaration
                ev.step("scope", via="global_in_incomplete_file")
                return Outcome("UNRESOLVED", "global", reason="partial_file")
            origin = val.external.get("origin")
            return Outcome("EXTERNAL", val.via if val.via == "global" else "external_" + str(origin), external=dict(val.external))
        if val.kind == "DEAD":
            o = val.outcome
            if not f.complete and o.kind == "UNRESOLVED" and o.reason in ("name_not_found", "member_not_found"):
                return Outcome("UNRESOLVED", o.method, reason="partial_file")
            return Outcome(o.kind, o.method, reason=o.reason, candidates=list(o.candidates))
        if val.kind == "VALUE":
            return Outcome("UNRESOLVED", val.via, reason="callable_value")          # a value of unknown kind is being called
        return Outcome("UNRESOLVED", val.via, reason="callable_value")        # a module or an instance is not callable
