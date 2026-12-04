"""
TypeScript call resolution: everything the JavaScript resolver does, plus DECLARED types.

A receiver gets a class (or interface) from a parameter or variable annotation, a property declaration, a function's return
annotation or an `as` assertion. A declared type is trusted but is an assumption (the value may be a subclass or the
annotation may lie), so such links are INFERRED with a caveat; a union, an intersection, a type parameter, a library type or
`any` gives no type. Types are looked up in the TYPE space (interfaces and aliases count), calls in the VALUE space.
"""
from __future__ import annotations

import re
from typing import Optional

from ..javascript.calls import CallResolver, Val, dead
from ..javascript.expr import split_chain
from ..layer import CallFacts, FileFacts, SymbolFacts, VariableFacts
from ..outcomes import Outcome
from ..types import EvidenceBuilder
from .annotations import _split_top, parse_type
from .classes import TsClassGraph
from .scopes import collapse_overloads

_NONNULL = re.compile(r"!(?=[.?]|$)")
_IDENT = r"[A-Za-z_$][\w$]*"
_STEP = re.compile(rf"\??\.?(#?{_IDENT}|this)")


def _parse_steps(text: str) -> Optional[list[tuple[str, bool]]]:
    """`a.b(x).c().d` -> [("a", False), ("b", True), ("c", True), ("d", False)]; None for anything else."""
    steps: list[tuple[str, bool]] = []
    i, first = 0, True
    while i < len(text):
        m = _STEP.match(text, i)
        if not m or (not first and not text[i:].startswith((".", "?."))):
            return None
        i, first = m.end(), False
        called = False
        if i < len(text) and text[i] == "(":
            end = _balanced_end(text, i)
            if end < 0:
                return None
            i, called = end + 1, True
        steps.append((m.group(1), called))
    return steps or None


def _balanced_end(text: str, start: int) -> int:
    depth, quote = 0, None
    for i in range(start, len(text)):
        ch = text[i]
        if quote:
            if ch == quote:
                quote = None
            continue
        if ch in "'\"`":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
    return -1


def _tail(text: str) -> Optional[list[str]]:
    """`.a?.b` -> ["a", "b"]; "" -> []; anything else None."""
    if not text:
        return []
    chain = split_chain("x" + text) if text.startswith((".", "?.")) else None
    return chain[1:] if chain else None


class TsCallResolver(CallResolver):
    class_graph_cls = TsClassGraph

    # ------------------------------------------------------------------ declared types

    def _type_value(self, text: Optional[str], f: FileFacts, owner: Optional[SymbolFacts], ev: EvidenceBuilder, via: str) -> Optional[Val]:
        """What a value of annotation `text` is: an INSTANCE of an internal class/interface, DEAD for a union, None for
        "no usable type" (primitive, library type, type parameter, alias, `any`, ...)."""
        t = parse_type(text)
        if t.kind == "NONE":
            return None
        if t.kind == "UNION":
            ev.step("type", text=(text or "")[:60], via="union")
            classes: list[SymbolFacts] = []
            for part in t.parts:
                one = self._type_value(part, f, owner, EvidenceBuilder("tmp"), via)
                if one is None or one.kind != "INSTANCE":
                    return dead("UNRESOLVED", "union_type", via)         # a library type or unknown part: nothing is proven
                classes.append(one.symbol)
            ev.downgrade("declared_type")
            return Val("INSTANCES", candidates=tuple(dict.fromkeys(classes)), via="declared_type")
        segs = split_chain(t.name or "")
        if segs is None or segs[0] in ("this", "super"):
            return None
        if len(segs) == 1 and segs[0] in self._type_parameters(owner):
            ev.step("type", name=segs[0], via="type_parameter")
            return None                                               # `<T>`: whatever the caller chose, not the class of that name
        saved, self._space = self._space, "type"
        try:
            sub = EvidenceBuilder("type")
            val = self._chain_value(segs, f, owner, sub)
        finally:
            self._space = saved
        if val.kind == "SYMBOL" and val.symbol.type in ("CLASS", "INTERFACE"):
            ev.step("type", name=t.name, cls=val.symbol.qualified_name, via=via)
            ev.downgrade("declared_type")
            return Val("INSTANCE", symbol=val.symbol, via="declared_type")
        return None

    def _type_parameters(self, owner: Optional[SymbolFacts]) -> set[str]:
        """Names of the type parameters of `owner` and of every enclosing symbol (`<T extends X>` -> T)."""
        names: set[str] = set()
        s = owner
        while s is not None:
            for tp in s.extra.get("type_parameters") or ():
                names.add(re.split(r"[\s=]", str(tp).strip(), maxsplit=1)[0])
            s = self.view.symbols.get(s.parent_id) if s.parent_id else None
        return names

    def _parameter_value(self, p, name: str, f: FileFacts, owner: Optional[SymbolFacts], ev: EvidenceBuilder) -> Val:
        typed = self._type_value(p.type_hint, f, self._param_scope(p), ev, "parameter_annotation") if p.type_hint else None
        return typed if typed is not None else Val("VALUE", via="parameter")

    def _param_scope(self, p) -> Optional[SymbolFacts]:
        return self.view.symbols.get(p.symbol_id)

    def _declared_variable(self, v: VariableFacts, name: str, f: FileFacts, ev: EvidenceBuilder) -> Optional[Val]:
        if not v.type_hint:
            return None
        owner = self.view.symbols.get(v.symbol_id) if v.symbol_id else None
        typed = self._type_value(v.type_hint, f, owner, ev, "variable_annotation")
        return typed

    def _declared_attribute(self, cls: SymbolFacts, name: str, static: bool, ev: EvidenceBuilder) -> Optional[Val]:
        """`private repo: Repo`, a parameter property, `field: T = ...`: every declaration of the attribute must agree."""
        found: Optional[Val] = None
        seen = 0
        for c in self.classes.chain(cls).classes:
            for v in self.classes.attribute_owners(c, name, static):
                if not v.type_hint:
                    continue
                seen += 1
                owner = self.view.symbols.get(v.symbol_id) if v.symbol_id else c
                val = self._type_value(v.type_hint, self.view.files[v.file_id], owner or c, ev, "attribute_annotation")
                if val is None or val.kind == "DEAD":
                    return val if val is not None else Val("VALUE", via="attribute")
                if found is not None and found.symbol.symbol_id != val.symbol.symbol_id:
                    return dead("UNRESOLVED", "union_type", "attribute")
                found = val
        return found

    def _class_member(self, cls, name, *, static, start, ev, via, val):
        out = super()._class_member(cls, name, static=static, start=start, ev=ev, via=via, val=val)
        if out.kind == "SYMBOL" and cls.type == "INTERFACE":
            ev.step("interface_member", iface=cls.qualified_name, name=name)
            ev.downgrade("interface_dispatch")                      # an implementation may behave differently
        return out

    # ------------------------------------------------------------------ extra callee shapes

    def _special_callee(self, call: CallFacts, expr: str, f: FileFacts, owner: Optional[SymbolFacts], ev: EvidenceBuilder) -> Optional[Val]:
        text = _NONNULL.sub("", expr.strip())                         # `x!.m()` : the non-null assertion changes nothing here
        shadow = frozenset(call.extra.get("lambda_params") or ())
        if text.startswith("(") and (end := _balanced_end(text, 0)) > 0:           # `(x as T).m()`
            tail = _tail(text[end + 1:])
            left, sep, ty = text[1:end].rpartition(" as ")
            if sep and tail:
                typed = self._type_value(ty, f, owner, ev, "type_assertion")
                if typed is None:
                    return dead("UNRESOLVED", "untyped_receiver")
                val = typed
                for seg in tail:
                    val = self._member(val, seg, ev)
                return val
            return None
        steps = _parse_steps(text)
        if steps is not None and any(called for _, called in steps):               # `make().m()`, `this.get().load().m()`
            val = self._head(steps[0][0], f, owner, ev, shadow)
            for k, (seg, called) in enumerate(steps):
                if k:
                    val = self._member(val, seg, ev)
                if called and k < len(steps) - 1:                                  # a call whose RESULT is used as a receiver
                    val = self._call_result(val, ev)
                if called and k == len(steps) - 1:
                    return val if val.kind == "DEAD" else dead("UNRESOLVED", "dynamic_callee")
            return val
        if text != expr.strip():                                      # only the non-null assertion differed
            segs = split_chain(text)
            return self._chain_value(segs, f, owner, ev, shadow) if segs else None
        return None

    def _call_result(self, fn: Val, ev: EvidenceBuilder) -> Val:
        """The value a call of `fn` produces, from its return annotation."""
        if fn.kind == "DEAD":
            return fn
        if fn.kind != "SYMBOL" or fn.symbol.type not in ("FUNCTION", "METHOD") or not fn.symbol.return_type:
            return dead("UNRESOLVED", "untyped_receiver")
        hs = fn.symbol
        typed = self._type_value(hs.return_type, self.view.files[hs.file_id], self.view.symbols.get(hs.parent_id) or hs, ev, "return_annotation")
        return typed if typed is not None else dead("UNRESOLVED", "untyped_receiver")

    # ------------------------------------------------------------------ namespaces, unions

    def _member(self, val: Val, name: str, ev: EvidenceBuilder) -> Val:
        if val.kind == "INSTANCES":
            return self._union_member(val, name, ev)
        if val.kind == "SYMBOL" and val.symbol.type == "NAMESPACE":
            kids = collapse_overloads([c for c in self.view.children.get(val.symbol.symbol_id, ()) if c.name == name])
            ev.step("namespace_member", ns=val.symbol.qualified_name, name=name)
            if len(kids) == 1 and kids[0].type in ("FUNCTION", "CLASS", "NAMESPACE", "ENUM", "METHOD"):
                return Val("SYMBOL", symbol=kids[0], via="namespace_member")
            return dead("UNRESOLVED", "member_not_found" if not kids else "rebound", "namespace_member")
        if val.kind == "SYMBOL" and val.symbol.type == "ENUM":
            return Val("VALUE", via="enum_member")
        return super()._member(val, name, ev)

    # ------------------------------------------------------------------ base classes and interfaces (TYPE space)

    def _expression_outcome(self, text: str, f: FileFacts, owner: Optional[SymbolFacts], ev: EvidenceBuilder) -> Outcome:
        segs = split_chain(_NONNULL.sub("", text))
        if segs is None or segs[0] in ("this", "super"):
            return Outcome("UNRESOLVED", "base", reason="unsupported_construct")
        saved, self._space = self._space, "type"
        try:
            val = self._chain_value(segs, f, owner, ev)
        finally:
            self._space = saved
        if val.kind == "SYMBOL" and val.symbol.type in ("CLASS", "INTERFACE"):
            ev.target_key(self.view.path_of(val.symbol.file_id), val.symbol.qualified_name)
            return Outcome("LINK", val.via, file_id=val.symbol.file_id, symbol_id=val.symbol.symbol_id, member_kind="symbol")
        if val.kind == "EXTERNAL":
            return Outcome("EXTERNAL", "external_base", external=val.external)
        if val.kind == "DEAD":
            return val.outcome
        return Outcome("UNRESOLVED", "base", reason="callable_value")

    def _union_member(self, val: Val, name: str, ev: EvidenceBuilder) -> Val:
        """`x: A | B` then `x.m`: the member of each alternative. One definition (inherited by all) is a link; several are
        ambiguous; a missing one on any alternative leaves nothing proven."""
        found: list[SymbolFacts] = []
        for cls in val.candidates:
            sub = self._class_member(cls, name, static=False, start=0, ev=EvidenceBuilder("tmp"), via="union_member", val=Val("INSTANCE", symbol=cls))
            if sub.kind != "SYMBOL":
                return dead("UNRESOLVED", "union_type", "union_member")
            found.append(sub.symbol)
        ev.step("union_member", name=name, alternatives=[c.qualified_name for c in val.candidates][:4])
        unique = list(dict.fromkeys(found))
        if len(unique) == 1:
            ev.downgrade("declared_type")
            return Val("SYMBOL", symbol=unique[0], via="union_member")
        from ..types import Candidate
        return dead("AMBIGUOUS", "union_type", "union_member", [Candidate(symbol_id=s.symbol_id, reason="union_alternative") for s in unique][:10])
