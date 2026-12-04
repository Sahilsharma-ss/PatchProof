"""
Java call resolution. Types come from declarations, so the result is a statement about the COMPILER'S binding:

  EXACT      the method the compiler binds from explicit declarations (static types, imports, overloading by arity and types)
  INFERRED   rests on an assumption: a type variable's bound, an overload narrowed with some argument types unknown, a name
             taken from the only on-demand import that could provide it, a method reference, a PARTIAL file
  AMBIGUOUS  several overloads fit and nothing known tells them apart (finite, listed)
  EXTERNAL   a JDK or library method (declared type outside the repository)
  UNRESOLVED a reason: untyped_receiver (lambda parameter, `var` of a complex initializer, generic result), member_not_found,
             external_base, mro_incomplete, name_not_found, unsupported_construct (anonymous class bodies), ...

Dynamic dispatch is not modelled: a call through a declared type links to the declaration it is bound to; overrides are
separate OVERRIDES edges.
"""
from __future__ import annotations

import uuid
from typing import Optional

from ..layer import CallFacts, LayerView, SymbolFacts
from ..outcomes import Outcome, make_resolution
from ..types import Candidate, EvidenceBuilder, Resolution
from . import expr as E
from .engine import Ctx, Engine, JType, Method, UNKNOWN, unknown
from .names import ENUM_METHODS, ENUM_STATIC, OBJECT_METHODS, jdk_members, origin_of

ANON = "<anonymous>"


class CallResolver:
    def __init__(self, view: LayerView, engine: Engine):
        self.view = view
        self.eng = engine

    # ------------------------------------------------------------------ public

    def resolve_all(self, files: Optional[set[uuid.UUID]] = None) -> dict[uuid.UUID, Resolution]:
        order = sorted((c for c in self.view.calls.values() if files is None or c.file_id in files),
                       key=lambda c: (self.view.path_of(c.file_id), c.line or 0, c.extra.get("column", 0), str(c.call_id)))
        return {c.call_id: self.resolve(c) for c in order}

    def resolve(self, call: CallFacts) -> Resolution:
        f = self.view.files[call.file_id]
        owner = self.view.symbols.get(call.source_symbol_id) if call.source_symbol_id else None
        cls = self.eng.enclosing_class(owner)
        names = frozenset(call.extra.get("lambda_params") or ())
        ctx = Ctx(f, owner, cls, names - {ANON}, static=bool(owner is not None and "static" in owner.tags), anonymous=ANON in names)
        ev = EvidenceBuilder("call").step("call", file=f.path, line=call.line, expr=(call.callee_expr or call.called_name)[:120],
                                          inside=owner.qualified_name if owner else None)
        ev.consulted(f.path, f.parse_status)
        out = self._dispatch(call, ctx, ev)
        for c in ctx.caveats:
            ev.downgrade(c)
        for step in ctx.steps:
            ev.step(*step[:1], **step[1])
        return make_resolution(out, ev, links_files=False)

    # ------------------------------------------------------------------ outcomes

    def _link(self, s: SymbolFacts, method: str, ev: EvidenceBuilder) -> Outcome:
        ev.target_key(self.view.path_of(s.file_id), s.qualified_name)
        ev.consulted(self.view.path_of(s.file_id), self.view.files[s.file_id].parse_status)
        return Outcome("LINK", method, file_id=s.file_id, symbol_id=s.symbol_id, member_kind="symbol")

    @staticmethod
    def _external(fqn: str, member: Optional[str], method: str, note: Optional[str] = None) -> Outcome:
        q = f"{fqn}.{member}" if member else fqn
        ext = {"module": fqn, "origin": origin_of(fqn), "qualname": q}
        return Outcome("EXTERNAL", method, external=ext)

    @staticmethod
    def _fail(reason: str, method: str = "call", candidates: Optional[list[SymbolFacts]] = None) -> Outcome:
        if candidates:
            return Outcome("AMBIGUOUS", method, reason=reason, candidates=[Candidate(symbol_id=s.symbol_id) for s in candidates[:10]])
        return Outcome("UNRESOLVED", method, reason=reason)

    def _from_type_failure(self, t: JType, method: str) -> Outcome:
        if t.kind == "AMBIGUOUS":
            return self._fail("multiple_providers", method, list(t.candidates))
        if t.kind != "UNKNOWN":                     # a type variable, primitive...: its NAME is not a reason code
            return self._fail("untyped_receiver", method)
        return self._fail({"var": "untyped_receiver", "unknown": "untyped_receiver"}.get(t.name or "", t.name or "untyped_receiver"), method)

    # ------------------------------------------------------------------ dispatch

    def _dispatch(self, call: CallFacts, ctx: Ctx, ev: EvidenceBuilder) -> Outcome:
        expr = call.callee_expr or call.called_name
        args = list(call.arguments)
        n = call.arg_count if call.arg_count is not None else len(args)
        if call.extra.get("is_method_ref"):
            return self._method_ref(call, ctx, ev)
        if call.extra.get("is_constructor"):
            return self._new(expr, args, n, ctx, ev, call)
        if call.called_name in ("this", "super") and call.call_kind == "NAME" and expr in ("this", "super"):
            return self._explicit_ctor(call.called_name, args, n, ctx, ev)
        if ctx.anonymous and self._anonymous_unsafe(call):
            ctx.steps.append(("scope", {"via": "inside_anonymous_class"}))
            return self._fail("unsupported_construct")
        if call.call_kind == "NAME":
            return self._unqualified(call.called_name, args, n, ctx, ev)
        recv = call.receiver or ""
        return self._qualified(recv, call.called_name, args, n, ctx, ev, is_super=bool(call.extra.get("is_super_call")))

    def _anonymous_unsafe(self, call: CallFacts) -> bool:
        """Inside an anonymous class body its own members (unknown to us) could shadow any simple name: only a call
        qualified by a TYPE (static) or a literal is safe."""
        if call.call_kind == "NAME":
            return True
        steps = E.parse(call.receiver or "")
        return steps is None or steps[0].kind in ("this", "super", "name", "call", "paren", "cast", "new")

    # ------------------------------------------------------------------ expression types

    def arg_types(self, args: list[str], n: int, ctx: Ctx) -> list[JType]:
        out = [self.type_of(a, ctx) for a in args[:n]]
        return out + [UNKNOWN] * (n - len(out))

    def type_of(self, text: str, ctx: Ctx, depth: int = 0) -> JType:
        if depth > 8:
            return unknown("depth_limit")
        steps = E.parse(text)
        if steps is None:
            return unknown("untyped_receiver")                  # a conditional, a lambda, an operator: no single declared type
        cur = self._head_type(steps[0], ctx, depth)
        for st in steps[1:]:
            cur = self._postfix(cur, st, ctx, depth)
            if cur.kind in ("UNKNOWN", "AMBIGUOUS", "NULL"):
                return cur
        return cur

    def _head_type(self, st: E.Step, ctx: Ctx, depth: int) -> JType:
        if st.kind == "lit":
            if st.text == "String":
                return JType("EXTERNAL", fqn="java.lang.String")
            return JType("NULL") if st.text == "null" else JType("PRIMITIVE", name=st.text)
        if st.kind == "this":
            return JType("CLASS", ctx.cls, self.eng.fqn(ctx.cls)) if ctx.cls else unknown("untyped_receiver")
        if st.kind == "super":
            return self._super_type(ctx.cls)
        if st.kind == "new":
            return self.eng.of_text(st.text, ctx)
        if st.kind == "newarray":
            return JType(*(lambda t: (t.kind, t.symbol, t.fqn, t.name, t.dims + 1, t.bound, t.assumed))(self.eng.of_text(st.text, ctx)))
        if st.kind == "cast":
            return self.eng.of_text(st.text, ctx)
        if st.kind == "paren":
            return self.type_of(st.text, ctx, depth + 1)
        if st.kind == "call":
            return self._call_result(None, st, ctx, depth)
        return self._name_type(st.text, ctx)

    def _super_type(self, cls: Optional[SymbolFacts]) -> JType:
        if cls is None:
            return unknown("untyped_receiver")
        for rel, t in self.eng.supertypes(cls):
            if rel == "extends" and cls.type != "INTERFACE":
                return t
        return JType("EXTERNAL", fqn="java.lang.Object")

    def _name_type(self, name: str, ctx: Ctx) -> JType:
        """A simple name read as an expression: a variable (local, parameter, field), else a type or package qualifier."""
        v = self._variable(name, ctx)
        if v is not None:
            return v
        t = self.eng.resolve_simple(name, ctx)
        if t.kind in ("CLASS", "EXTERNAL"):
            return JType("TYPEREF", t.symbol, t.fqn, assumed=t.assumed)
        if t.kind == "AMBIGUOUS":
            return t
        if name[:1].islower():
            return JType("PACKAGE", name=name)
        return t

    def _variable(self, name: str, ctx: Ctx) -> Optional[JType]:
        if name in ctx.shadow:                                    # a lambda parameter: typed only when written `(T y) -> ...`
            typed = [v for v in self.view.variables_by_symbol.get(ctx.owner.symbol_id, ()) if ctx.owner is not None
                     and v.name == name and (v.extra or {}).get("kind") == "LAMBDA_PARAM"] if ctx.owner is not None else []
            if len(typed) == 1 and typed[0].type_hint:
                return self.eng.of_text(typed[0].type_hint, ctx)
            return unknown("untyped_receiver")
        if ctx.owner is not None:
            rows = [v for v in self.view.variables_by_symbol.get(ctx.owner.symbol_id, ()) if v.name == name and v.scope in ("LOCAL", None)]
            if rows:
                hints = {v.type_hint for v in rows}
                if len(hints) > 1:
                    return unknown("rebound")
                return self._declared(rows[0], ctx)
            ps = [p for p in self.view.parameters.get(ctx.owner.symbol_id, ()) if p.name == name]
            if ps:
                return self.eng.of_text(ps[0].type_hint, Ctx(ctx.file, ctx.owner, ctx.cls))
            if ctx.owner.type == "METHOD":                      # a local of an enclosing method (local / anonymous classes)
                pass
        for c in self.eng.outer_chain(ctx.cls):
            decl, owner_cls, ambiguous = self.eng.find_field(c, name, ctx.cls)
            if decl is not None:
                if ambiguous:
                    return unknown("rebound")
                t = self.eng.of_text(decl.type_hint, Ctx(self.eng.file_of(owner_cls), owner_cls, owner_cls))
                return t
        return None

    def _declared(self, v, ctx: Ctx) -> JType:
        if v.type_hint and v.type_hint != "var":
            return self.eng.of_text(v.type_hint, ctx)
        if v.kind in ("ANNOTATED", "ASSIGN", "WITH", None) and v.value:      # `var x = <initializer>`
            t = self.type_of(v.value, ctx, 1)
            if t.is_known:
                ctx.note("var_inferred")
            return t if t.is_known else unknown("untyped_receiver")
        return unknown("untyped_receiver")

    def _postfix(self, cur: JType, st: E.Step, ctx: Ctx, depth: int) -> JType:
        if cur.kind == "PACKAGE":
            if st.kind == "field":
                # `java.util.List`: grow the package prefix until a class appears
                name = f"{cur.name}.{st.text}"
                t = self.eng._qualified(name.split("."), ctx) if st.text[:1].isupper() else None
                if t is not None and t.kind in ("CLASS", "EXTERNAL"):
                    return JType("TYPEREF", t.symbol, t.fqn)
                return JType("PACKAGE", name=name)
            return unknown("untyped_receiver")
        if st.kind == "field":
            return self._field_type(cur, st.text, ctx)
        if st.kind == "index":
            return cur.element() if cur.dims > 0 else unknown("untyped_receiver")
        if st.kind == "call":
            return self._call_result(cur, st, ctx, depth)
        return unknown("unsupported_construct")

    def _field_type(self, cur: JType, name: str, ctx: Ctx) -> JType:
        if name == "class" and cur.kind == "TYPEREF":
            return JType("EXTERNAL", fqn="java.lang.Class")
        if cur.dims > 0:
            return JType("PRIMITIVE", name="int") if name == "length" else unknown("untyped_receiver")
        if cur.kind in ("CLASS", "TYPEREF") and cur.symbol is not None:
            cls = cur.symbol
            if cur.kind == "TYPEREF":
                nested = self.eng.member_types(cls, name)
                if len(nested) == 1:
                    return JType("TYPEREF", nested[0], self.eng.fqn(nested[0]))
            decl, owner_cls, ambiguous = self.eng.find_field(cls, name, ctx.cls)
            if decl is None:
                _, ext, complete = self.eng.ancestors(cls)
                return unknown("member_not_found" if (not ext and complete) else "external_base")
            if ambiguous:
                return unknown("rebound")
            return self.eng.of_text(decl.type_hint, Ctx(self.eng.file_of(owner_cls), owner_cls, owner_cls))
        if cur.kind == "TYPEREF" and cur.fqn == "java.lang.System" and name in ("out", "err"):
            return JType("EXTERNAL", fqn="java.io.PrintStream")
        if cur.kind == "TYPEREF" and cur.fqn == "java.lang.System" and name == "in":
            return JType("EXTERNAL", fqn="java.io.InputStream")
        if cur.kind == "TYPEREF" and cur.fqn:                    # `Outer.Inner` of an external type
            return JType("TYPEREF", fqn=f"{cur.fqn}.{name}") if name[:1].isupper() else unknown("untyped_receiver")
        return unknown("untyped_receiver")

    def _call_result(self, recv: Optional[JType], st: E.Step, ctx: Ctx, depth: int) -> JType:
        """The declared return type of the method a call step binds to, or unknown."""
        args = self.arg_types(list(st.args), st.nargs, ctx)
        if recv is None:
            methods, _ = self._visible_unqualified(st.text, ctx)
        else:
            if recv.kind not in ("CLASS", "TYPEREF") or recv.symbol is None:
                if recv.kind == "TYPEVAR" and recv.bound is not None and recv.bound.kind == "CLASS":
                    methods, _ = self.eng.find_methods(recv.bound.symbol, st.text, ctx.cls)
                else:
                    return unknown("untyped_receiver")
            else:
                methods, _ = self.eng.find_methods(recv.symbol, st.text, ctx.cls)
        chosen, _ = self.eng.select(methods, args, ctx)
        if len(chosen) != 1:
            return unknown("untyped_receiver")
        m = chosen[0]
        ret = m.symbol.return_type
        if not ret:
            return unknown("untyped_receiver")
        t = self.eng.of_text(ret, Ctx(self.eng.file_of(m.owner), m.symbol, m.owner))
        return t if t.kind in ("CLASS", "EXTERNAL", "PRIMITIVE") else unknown("untyped_receiver")

    # ------------------------------------------------------------------ method lookup helpers

    def _visible_unqualified(self, name: str, ctx: Ctx) -> tuple[list[Method], bool]:
        """Methods an unqualified `name(...)` can mean: the innermost enclosing class that has any member of that name."""
        for c in self.eng.outer_chain(ctx.cls):
            ms, incomplete = self.eng.find_methods(c, name, ctx.cls)
            if ms:
                return ms, incomplete
            if incomplete:
                return [], True
        return [], False

    def _pick(self, methods: list[Method], args: list[JType], ctx: Ctx, ev: EvidenceBuilder, how: str, *, static_only: bool = False) -> Outcome:
        if static_only:
            methods = [m for m in methods if m.static]
        chosen, known = self.eng.select(methods, args, ctx)
        if not chosen:
            ctx.steps.append(("overload", {"via": "no_applicable_method", "candidates": len(methods)}))
            return self._fail("unsupported_construct", how)
        arity_only = len([m for m in methods if self.eng.applicable(m, [UNKNOWN] * len(args), ctx) is not None])
        if len(chosen) == 1:
            if not known and arity_only > 1:
                ctx.note("overload_by_partial_types")
            m = chosen[0]
            ctx.steps.append(("method", {"cls": m.owner.qualified_name, "name": m.symbol.name, "line": m.symbol.start_line, "params": list(m.params)[:4]}))
            return self._link(m.symbol, how, ev)
        ctx.steps.append(("overload", {"via": "several_applicable", "count": len(chosen)}))
        return self._fail("overloaded", how, [m.symbol for m in chosen])

    def _record_accessor(self, cls: Optional[SymbolFacts], name: str, nargs: int, ctx: Ctx, ev: EvidenceBuilder) -> Optional[Outcome]:
        """`x()` of a record `R(int x)`: the accessor the compiler generates is declared by the record header."""
        if cls is not None and "record" in cls.tags and nargs == 0 and any(
                v.name == name and v.scope == "INSTANCE" for vs in self.eng.fields_of(cls).values() for v in vs):
            ctx.note("implicit_accessor")
            return self._link(cls, "record_accessor", ev)
        return None

    def _implicit(self, cls: Optional[SymbolFacts], name: str, how: str) -> Optional[Outcome]:
        """Members every type has without declaring them: Object's, an enum's, a record's accessors."""
        if name in OBJECT_METHODS:
            return self._external("java.lang.Object", name, how)
        if cls is not None and cls.type == "ENUM" and (name in ENUM_STATIC or name in ENUM_METHODS):
            return self._external("java.lang.Enum", name, how)
        return None

    # ------------------------------------------------------------------ unqualified calls

    def _unqualified(self, name: str, args: list[str], n: int, ctx: Ctx, ev: EvidenceBuilder) -> Outcome:
        types = self.arg_types(args, n, ctx)
        methods, incomplete = self._visible_unqualified(name, ctx)
        if methods:
            return self._pick(methods, types, ctx, ev, "implicit_this" if not ctx.static else "static_call")
        if incomplete:                                           # a supertype outside the repository might declare it
            return self._fail(self._incomplete_reason(ctx.cls), "implicit_this")
        for c in self.eng.outer_chain(ctx.cls):
            provider = self.eng.external_provider(c, name)
            if provider is not None:
                return self._external(provider, name, "external_" + origin_of(provider))
        sstatic = self._static_import(name, types, ctx, ev)
        if sstatic is not None:
            return sstatic
        acc = self._record_accessor(ctx.cls, name, n, ctx, ev)
        if acc is not None:
            return acc
        impl = self._implicit(ctx.cls, name, "implicit_this")
        if impl is not None:
            return impl
        return self._fail("name_not_found", "implicit_this")

    def _incomplete_reason(self, cls: Optional[SymbolFacts]) -> str:
        if cls is None:
            return "name_not_found"
        _, external, complete = self.eng.ancestors(cls)
        return "external_base" if external else "mro_incomplete"

    def _static_import(self, name: str, types: list[JType], ctx: Ctx, ev: EvidenceBuilder) -> Optional[Outcome]:
        _, _, sstatic, dstatic = self.eng.file_imports(ctx.file)
        for imp in sstatic:
            if imp.name == name:
                t = self.eng._by_fqn(imp.module)
                if t.kind == "CLASS":
                    ms, _ = self.eng.find_methods(t.symbol, name, ctx.cls)
                    if ms:
                        return self._pick(ms, types, ctx, ev, "static_import", static_only=True)
                    return self._fail("member_not_found", "static_import")
                if t.kind == "EXTERNAL":
                    return self._external(t.fqn, name, "static_import")
        cands: list[tuple[JType, list[Method]]] = []
        external = []
        for imp in dstatic:
            t = self.eng._by_fqn(imp.module)
            if t.kind == "CLASS":
                ms, _ = self.eng.find_methods(t.symbol, name, ctx.cls)
                ms = [m for m in ms if m.static]
                if ms:
                    cands.append((t, ms))
            elif t.kind == "EXTERNAL":
                external.append(t)
        if len(cands) == 1 and not external:
            return self._pick(cands[0][1], types, ctx, ev, "static_import")
        if not cands and len(external) == 1:
            ctx.note("static_wildcard_assumed")
            return self._external(external[0].fqn, name, "static_import")
        if cands or external:
            return self._fail("wildcard_unknown", "static_import")
        return None

    # ------------------------------------------------------------------ qualified calls

    def _qualified(self, recv: str, name: str, args: list[str], n: int, ctx: Ctx, ev: EvidenceBuilder, *, is_super: bool) -> Outcome:
        types = self.arg_types(args, n, ctx)
        if ctx.anonymous and recv.strip() == "this":
            return self._fail("unsupported_construct")
        t = self._super_type(ctx.cls) if is_super else self.type_of(recv, ctx)
        how = "super_call" if is_super else "this_call" if recv.strip() == "this" else "typed_receiver"
        if t.kind == "TYPEREF":
            how = "static_call"
        return self._on_type(t, name, types, ctx, ev, how, static=(t.kind == "TYPEREF"))

    def _on_type(self, t: JType, name: str, types: list[JType], ctx: Ctx, ev: EvidenceBuilder, how: str, *, static: bool = False) -> Outcome:
        for a in t.assumed:
            ctx.note(a)
        if t.dims > 0 and t.kind != "TYPEREF":
            return self._external("java.lang.Object", name, how) if name in OBJECT_METHODS else self._fail("untyped_receiver", how)
        if t.kind in ("CLASS", "TYPEREF") and t.symbol is not None:
            cls = t.symbol
            ms, incomplete = self.eng.find_methods(cls, name, ctx.cls)
            if ms:
                return self._pick(ms, types, ctx, ev, how, static_only=static)
            provider = self.eng.external_provider(cls, name)
            if provider is not None:
                return self._external(provider, name, "external_" + origin_of(provider))
            impl = self._implicit(cls, name, how)
            if impl is not None and not (incomplete and name not in OBJECT_METHODS):
                return impl
            if incomplete:
                return self._fail(self._incomplete_reason(cls), how)
            return self._fail("member_not_found", how)
        if t.kind in ("EXTERNAL", "TYPEREF") and t.fqn:
            members = jdk_members(t.fqn)
            if members is not None and name not in members and t.kind == "EXTERNAL":
                return self._fail("member_not_found", how)               # a listed JDK type: its members are all known
            return self._external(t.fqn, name, "external_" + origin_of(t.fqn))
        if t.kind == "TYPEVAR":
            if t.bound is not None and t.bound.kind == "CLASS":
                ctx.note("type_variable_bound")
                return self._on_type(t.bound, name, types, ctx, ev, how)
            if name in OBJECT_METHODS:
                return self._external("java.lang.Object", name, how)
            return self._fail("untyped_receiver", how)
        if t.kind == "PACKAGE":
            return self._fail("name_not_found", how)
        return self._from_type_failure(t, how)

    # ------------------------------------------------------------------ constructors, method references

    def _new(self, type_text: str, args: list[str], n: int, ctx: Ctx, ev: EvidenceBuilder, call: CallFacts) -> Outcome:
        t = self.eng.of_text(type_text, ctx)
        for a in t.assumed:
            ctx.note(a)
        if t.kind == "CLASS":
            cons = self.eng.constructors(t.symbol)
            if cons:
                types = self.arg_types(args, n, ctx)
                chosen, _ = self.eng.select(cons, types, ctx)
                if len(chosen) == 1:
                    ctx.steps.append(("constructor", {"cls": t.symbol.qualified_name, "line": chosen[0].symbol.start_line, "arity": n}))
            return self._link(t.symbol, "constructor", ev)
        if t.kind == "EXTERNAL":
            return self._external(t.fqn, None, "constructor")
        if t.kind == "TYPEVAR":
            return self._fail("unsupported_construct", "constructor")
        return self._from_type_failure(t, "constructor")

    def _explicit_ctor(self, word: str, args: list[str], n: int, ctx: Ctx, ev: EvidenceBuilder) -> Outcome:
        cls = ctx.cls
        if cls is None:
            return self._fail("unsupported_construct", "explicit_constructor")
        types = self.arg_types(args, n, ctx)
        if word == "this":
            cons = self.eng.constructors(cls)
            if not cons:
                return self._link(cls, "explicit_constructor", ev)
            return self._pick(cons, types, ctx, ev, "explicit_constructor")
        sup = self._super_type(cls)
        if sup.kind == "CLASS":
            cons = self.eng.constructors(sup.symbol)
            if cons:
                chosen, _ = self.eng.select(cons, types, ctx)
                if len(chosen) == 1:
                    ctx.steps.append(("constructor", {"cls": sup.symbol.qualified_name, "line": chosen[0].symbol.start_line, "arity": n}))
            return self._link(sup.symbol, "super_constructor", ev)
        if sup.kind == "EXTERNAL":
            return self._external(sup.fqn, None, "super_constructor")
        return self._from_type_failure(sup, "super_constructor")

    def _method_ref(self, call: CallFacts, ctx: Ctx, ev: EvidenceBuilder) -> Outcome:
        ctx.note("method_reference")
        name = call.called_name
        if call.extra.get("is_constructor"):
            return self._new(name, [], 0, ctx, ev, call)
        recv = call.receiver or ""
        t = self.type_of(recv, ctx) if recv else unknown("untyped_receiver")
        if t.kind in ("CLASS", "TYPEREF") and t.symbol is not None:
            ms, incomplete = self.eng.find_methods(t.symbol, name, ctx.cls)
            if len(ms) == 1:
                ctx.steps.append(("method", {"cls": ms[0].owner.qualified_name, "name": name, "line": ms[0].symbol.start_line}))
                return self._link(ms[0].symbol, "method_reference", ev)
            if len(ms) > 1:
                return self._fail("overloaded", "method_reference", [m.symbol for m in ms])
            if incomplete:
                return self._fail(self._incomplete_reason(t.symbol), "method_reference")
            impl = self._implicit(t.symbol, name, "method_reference")
            return impl or self._fail("member_not_found", "method_reference")
        if t.kind in ("EXTERNAL", "TYPEREF") and t.fqn:
            return self._external(t.fqn, name, "method_reference")
        return self._from_type_failure(t, "method_reference")
