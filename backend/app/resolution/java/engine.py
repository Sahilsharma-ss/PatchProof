"""
The static-semantics engine of the Java resolver: which type a name denotes, what a type's members are, which overload a call
selects, what type an expression has. Java is statically typed, so most of this is explicit in the source; whatever is not
(generic substitution, lambda parameters, `var` from a complex initializer, anonymous-class members) is reported as unknown,
never guessed.
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from typing import Optional

from ..layer import FileFacts, ImportFacts, LayerView, ParameterFacts, SymbolFacts, VariableFacts
from .names import BOXES, ENUM_METHODS, ENUM_STATIC, JAVA_LANG, OBJECT_METHODS, WIDENING, ext_relation, jdk_members, origin_of
from .typeref import TypeRef, parse_type

TYPE_KINDS = ("CLASS", "INTERFACE", "ENUM")
MAX_DEPTH = 10
from .names import EXT_SUPERS as _EXT
EXT_SUPERS_KEYS = frozenset(_EXT)


@dataclass(frozen=True)
class JType:
    kind: str                           # CLASS | EXTERNAL | PRIMITIVE | TYPEVAR | NULL | UNKNOWN | AMBIGUOUS
    symbol: Optional[SymbolFacts] = None
    fqn: Optional[str] = None           # EXTERNAL: fully qualified name
    name: Optional[str] = None          # PRIMITIVE keyword / TYPEVAR name / UNKNOWN reason
    dims: int = 0
    bound: Optional["JType"] = None     # TYPEVAR: its first bound
    assumed: tuple[str, ...] = ()       # assumptions the type rests on (caveats of the link)
    candidates: tuple[SymbolFacts, ...] = ()

    def element(self) -> "JType":
        return JType(self.kind, self.symbol, self.fqn, self.name, max(0, self.dims - 1), self.bound, self.assumed)

    @property
    def is_known(self) -> bool:
        return self.kind in ("CLASS", "EXTERNAL", "PRIMITIVE", "TYPEVAR")


UNKNOWN = JType("UNKNOWN", name="unknown")


def unknown(reason: str) -> JType:
    return JType("UNKNOWN", name=reason)


@dataclass
class Ctx:
    """Where an expression or name is read: the file, the enclosing method (or class), the innermost class."""
    file: FileFacts
    owner: Optional[SymbolFacts]
    cls: Optional[SymbolFacts]
    shadow: frozenset = frozenset()
    static: bool = False
    anonymous: bool = False
    caveats: list = field(default_factory=list)
    steps: list = field(default_factory=list)

    def note(self, caveat: str) -> None:
        if caveat not in self.caveats:
            self.caveats.append(caveat)


@dataclass(frozen=True)
class Method:
    symbol: SymbolFacts
    owner: SymbolFacts                  # the declaring type
    params: tuple[str, ...]             # declared parameter type texts
    varargs: bool
    static: bool

    @property
    def arity(self) -> int:
        return len(self.params)


class Engine:
    def __init__(self, view: LayerView):
        self.view = view
        self.by_fqn: dict[str, SymbolFacts] = {}
        self.top_by_package: dict[str, dict[str, SymbolFacts]] = {}
        self.packages: set[str] = set()
        self.file_tops: dict[uuid.UUID, list[SymbolFacts]] = {}
        self._fqn: dict[uuid.UUID, str] = {}
        self._supers: dict[uuid.UUID, list[tuple[str, JType]]] = {}
        self._active: set = set()
        self._methods: dict[uuid.UUID, list[Method]] = {}
        self._fields: dict[uuid.UUID, dict[str, list[VariableFacts]]] = {}
        self._imports: dict[uuid.UUID, tuple[dict, list, list, list]] = {}
        for f in sorted(view.files.values(), key=lambda x: x.path):
            pkg = f.package or ""
            for s in view.symbols_by_file.get(f.file_id, ()):
                if s.type in TYPE_KINDS and "." not in s.qualified_name:
                    self.file_tops.setdefault(f.file_id, []).append(s)
                    self.top_by_package.setdefault(pkg, {}).setdefault(s.name, s)
                    self.packages.add(pkg)
                if s.type in TYPE_KINDS:
                    fq = (pkg + "." if pkg else "") + s.qualified_name
                    self._fqn[s.symbol_id] = fq
                    self.by_fqn.setdefault(fq, s)

    # ------------------------------------------------------------------ structure

    def fqn(self, cls: SymbolFacts) -> str:
        return self._fqn.get(cls.symbol_id, cls.qualified_name)

    def file_of(self, s: SymbolFacts) -> FileFacts:
        return self.view.files[s.file_id]

    def enclosing_class(self, s: Optional[SymbolFacts]) -> Optional[SymbolFacts]:
        while s is not None:
            if s.type in TYPE_KINDS:
                return s
            s = self.view.symbols.get(s.parent_id) if s.parent_id else None
        return None

    def outer_chain(self, cls: Optional[SymbolFacts]) -> list[SymbolFacts]:
        out = []
        c = cls
        while c is not None:
            if c.type in TYPE_KINDS:
                out.append(c)
            c = self.view.symbols.get(c.parent_id) if c.parent_id else None
        return out

    def top_of(self, cls: Optional[SymbolFacts]) -> Optional[uuid.UUID]:
        """The outermost class around `cls` (private members are visible inside one outermost class)."""
        chain = self.outer_chain(cls)
        return chain[-1].symbol_id if chain else None

    @staticmethod
    def is_private(symbol: SymbolFacts) -> bool:
        return "private" in (symbol.extra.get("modifiers") or ())

    def member_types(self, cls: SymbolFacts, name: str) -> list[SymbolFacts]:
        return [c for c in self.view.children.get(cls.symbol_id, ()) if c.type in TYPE_KINDS and c.name == name]

    def type_params(self, s: Optional[SymbolFacts]) -> dict[str, Optional[str]]:
        """Type parameters in scope at `s` (its own, its methods', its enclosing classes'): name -> first bound text."""
        out: dict[str, Optional[str]] = {}
        while s is not None:
            for tp in s.extra.get("type_parameters") or ():
                m = re.match(r"\s*([A-Za-z_$][\w$]*)(?:\s+extends\s+([^&]+))?", str(tp))
                if m and m.group(1) not in out:
                    out[m.group(1)] = (m.group(2) or "").strip() or None
            s = self.view.symbols.get(s.parent_id) if s.parent_id else None
        return out

    # ------------------------------------------------------------------ imports of one file

    def file_imports(self, f: FileFacts):
        """(single-type {name: ImportFacts}, on-demand type/package imports, single static, on-demand static)."""
        got = self._imports.get(f.file_id)
        if got is None:
            single: dict[str, ImportFacts] = {}
            demand: list[ImportFacts] = []
            sstatic: list[ImportFacts] = []
            dstatic: list[ImportFacts] = []
            for imp in self.view.imports_by_file.get(f.file_id, ()):
                static = bool(imp.extra.get("is_static"))
                if static:
                    (dstatic if imp.is_star else sstatic).append(imp)
                elif imp.is_star:
                    demand.append(imp)
                elif imp.name:
                    single.setdefault(imp.name, imp)
            got = self._imports[f.file_id] = (single, demand, sstatic, dstatic)
        return got

    # ------------------------------------------------------------------ type names

    def resolve_name(self, text: str, ctx: Ctx) -> JType:
        """What the (possibly dotted) type name `text` denotes where it is read."""
        segs = text.split(".")
        first = self.resolve_simple(segs[0], ctx)
        if first.kind in ("CLASS", "EXTERNAL", "TYPEVAR"):
            cur = first
            for seg in segs[1:]:
                cur = self._member_type(cur, seg)
                if not cur.is_known:
                    return cur
            return cur
        if len(segs) == 1 or first.kind == "AMBIGUOUS":
            return first
        return self._qualified(segs, ctx)

    def _member_type(self, t: JType, name: str) -> JType:
        if t.kind == "CLASS":
            found = self.member_types(t.symbol, name)
            if len(found) == 1:
                return JType("CLASS", found[0], self.fqn(found[0]), assumed=t.assumed)
            if not found:                               # an inherited member type, or a missing one
                for _, sup in self.supertypes(t.symbol):
                    if sup.kind == "CLASS":
                        got = self._member_type(sup, name)
                        if got.kind == "CLASS":
                            return got
                return unknown("member_not_found")
            return unknown("rebound")
        if t.kind == "EXTERNAL":
            return JType("EXTERNAL", fqn=f"{t.fqn}.{name}", assumed=t.assumed)
        return unknown("member_not_found")

    def _qualified(self, segs: list[str], ctx: Ctx) -> JType:
        """`a.b.C` / `a.b.C.D`: the longest prefix that names a package, then a class of it."""
        for k in range(len(segs) - 1, 0, -1):
            pkg, cls = ".".join(segs[:k]), segs[k]
            top = self.top_by_package.get(pkg, {}).get(cls)
            if top is not None:
                cur = JType("CLASS", top, self.fqn(top))
                for seg in segs[k + 1:]:
                    cur = self._member_type(cur, seg)
                    if not cur.is_known:
                        return cur
                return cur
            if pkg in self.packages:
                return unknown("member_not_found")       # an internal package that has no such class
        if segs[0][:1].islower():
            return JType("EXTERNAL", fqn=".".join(segs))  # a package-qualified name of the JDK or a library
        return unknown("name_not_found")

    def resolve_simple(self, name: str, ctx: Ctx) -> JType:
        tparams = self.type_params(ctx.owner or ctx.cls)
        if name in tparams:
            b = tparams[name]
            bound = self.resolve_name(re.split(r"[<&\s]", b)[0], ctx) if b else None
            return JType("TYPEVAR", name=name, bound=bound if bound is not None and bound.is_known else None)
        o = ctx.owner                                               # local classes of the enclosing method(s)
        while o is not None:
            local = [c for c in self.view.children.get(o.symbol_id, ()) if c.type in TYPE_KINDS and c.name == name]
            if len(local) == 1:
                return JType("CLASS", local[0], self.fqn(local[0]))
            o = self.view.symbols.get(o.parent_id) if o.parent_id else None
        for c in self.outer_chain(ctx.cls):                         # member types, innermost class outwards
            found = self.member_types(c, name)
            if len(found) == 1:
                return JType("CLASS", found[0], self.fqn(found[0]))
            if len(found) > 1:
                return unknown("rebound")
            if c.name == name:
                return JType("CLASS", c, self.fqn(c))
            for _, sup in self.supertypes(c):                       # inherited member types
                if sup.kind == "CLASS":
                    got = self._member_type(sup, name)
                    if got.kind == "CLASS":
                        return got
        single, demand, _, _ = self.file_imports(ctx.file)
        imp = single.get(name)
        if imp is not None:
            return self._by_fqn(f"{imp.module}.{name}")
        for top in self.file_tops.get(ctx.file.file_id, ()):
            if top.name == name:
                return JType("CLASS", top, self.fqn(top))
        pkg = ctx.file.package or ""
        top = self.top_by_package.get(pkg, {}).get(name)
        if top is not None:
            return JType("CLASS", top, self.fqn(top))
        internal: list[JType] = []
        external: list[str] = []
        for imp in demand:
            p = imp.module + ("." + imp.name if imp.name and imp.name != "*" else "")
            top = self.top_by_package.get(imp.module, {}).get(name) if imp.module in self.packages else None
            if top is not None:
                internal.append(JType("CLASS", top, self.fqn(top)))
            elif p in self.by_fqn:
                inner = self.member_types(self.by_fqn[p], name)
                if inner:
                    internal.append(JType("CLASS", inner[0], self.fqn(inner[0])))
            elif p not in self.packages and imp.module not in self.packages:
                external.append(p)
        if len({t.symbol.symbol_id for t in internal}) == 1:
            return internal[0]
        if len(internal) > 1:
            return JType("AMBIGUOUS", name="multiple_providers", candidates=tuple(t.symbol for t in internal))
        if name in JAVA_LANG:
            return JType("EXTERNAL", fqn=f"java.lang.{name}")
        if len(external) == 1:
            return JType("EXTERNAL", fqn=f"{external[0]}.{name}", assumed=("wildcard_import_assumed",))
        if len(external) > 1:
            return unknown("wildcard_unknown")
        return unknown("name_not_found")

    def _by_fqn(self, fqn: str) -> JType:
        s = self.by_fqn.get(fqn)
        if s is not None:
            return JType("CLASS", s, fqn)
        outer, _, inner = fqn.rpartition(".")
        if outer in self.by_fqn:                                    # import a.b.Outer.Inner
            found = self.member_types(self.by_fqn[outer], inner)
            return JType("CLASS", found[0], self.fqn(found[0])) if found else unknown("member_not_found")
        if outer in self.packages:                                  # an internal package that has no such class
            return unknown("member_not_found")
        return JType("EXTERNAL", fqn=fqn)

    def of_text(self, text: Optional[str], ctx: Ctx) -> JType:
        """The type a declaration `text` names, in the context `ctx`."""
        t = parse_type(text)
        if t.kind == "PRIMITIVE":
            return JType("PRIMITIVE", name=t.name, dims=t.dims)
        if t.kind == "NAME":
            r = self.resolve_name(t.name, ctx)
            return JType(r.kind, r.symbol, r.fqn, r.name, t.dims, r.bound, r.assumed, r.candidates)
        if t.kind == "VAR":
            return unknown("var")
        return unknown("unsupported_construct")

    # ------------------------------------------------------------------ supertypes

    def supertypes(self, cls: SymbolFacts) -> list[tuple[str, JType]]:
        """[(relation, type)] for `extends` and `implements`, resolved in the class's own context (cached)."""
        got = self._supers.get(cls.symbol_id)
        if got is not None:
            return got
        if cls.symbol_id in self._active:
            return []
        self._active.add(cls.symbol_id)
        try:
            parent = self.enclosing_class(self.view.symbols.get(cls.parent_id)) if cls.parent_id else None
            ctx = Ctx(self.file_of(cls), cls, parent)       # the class's own type parameters, its enclosing classes' members
            out: list[tuple[str, JType]] = []
            for text in cls.base_classes:
                out.append(("extends", self.of_text(text, ctx)))
            for text in cls.extra.get("interfaces") or ():
                out.append(("implements", self.of_text(text, ctx)))
        finally:
            self._active.discard(cls.symbol_id)
        self._supers[cls.symbol_id] = out
        return out

    def ancestors(self, cls: SymbolFacts) -> tuple[list[SymbolFacts], list[JType], bool]:
        """All internal supertypes (nearest first, breadth-first), the external ones, and whether the closure is complete
        (no unresolved supertype)."""
        seen: set = {cls.symbol_id}
        internal: list[SymbolFacts] = []
        external: list[JType] = []
        complete = True
        queue = [cls]
        while queue:
            cur = queue.pop(0)
            for _, t in self.supertypes(cur):
                if t.kind == "CLASS":
                    if t.symbol.symbol_id not in seen:
                        seen.add(t.symbol.symbol_id)
                        internal.append(t.symbol)
                        queue.append(t.symbol)
                elif t.kind == "EXTERNAL":
                    external.append(t)
                else:
                    complete = False
        return internal, external, complete

    def is_subtype(self, a: SymbolFacts, b: SymbolFacts) -> bool:
        return a.symbol_id == b.symbol_id or any(s.symbol_id == b.symbol_id for s in self.ancestors(a)[0])

    # ------------------------------------------------------------------ members

    def methods_of(self, cls: SymbolFacts) -> list[Method]:
        got = self._methods.get(cls.symbol_id)
        if got is None:
            got = []
            for m in self.view.children.get(cls.symbol_id, ()):
                if m.type != "METHOD":
                    continue
                ps = self.view.parameters.get(m.symbol_id, [])
                got.append(Method(m, cls, tuple(p.type_hint or "" for p in ps),
                                  "varargs" in m.tags or any(p.kind == "VAR_POSITIONAL" for p in ps),
                                  "static" in m.tags or cls.type == "INTERFACE" and "static" in m.tags))
            self._methods[cls.symbol_id] = got
        return got

    def fields_of(self, cls: SymbolFacts) -> dict[str, list[VariableFacts]]:
        got = self._fields.get(cls.symbol_id)
        if got is None:
            got = {}
            for v in self.view.variables_by_file.get(cls.file_id, ()):
                owner = self.view.symbols.get(v.symbol_id) if v.symbol_id else None
                if owner is None or v.scope not in ("INSTANCE", "CLASS"):
                    continue
                if owner.symbol_id == cls.symbol_id or (owner.parent_id == cls.symbol_id and owner.type == "METHOD"):
                    got.setdefault(v.name, []).append(v)
            self._fields[cls.symbol_id] = got
        return got

    def find_field(self, cls: SymbolFacts, name: str, access: Optional[SymbolFacts] = None) -> tuple[Optional[VariableFacts], Optional[SymbolFacts], bool]:
        """(declaration, declaring class, ambiguous) of field `name` seen from `cls` (own, then supertypes)."""
        for c in [cls, *self.ancestors(cls)[0]]:
            rows = [v for v in self.fields_of(c).get(name, ()) if v.type_hint or v.value is not None]
            if c is not cls and access is not None:                  # a private field of a superclass is not inherited
                rows = [v for v in rows if not self._private_var(v) or self.top_of(c) == self.top_of(access)]
            hints = {v.type_hint for v in rows if v.type_hint}
            if rows:
                declared = next((v for v in rows if v.type_hint), rows[0])
                return declared, c, len(hints) > 1
        return None, None, False

    def _private_var(self, v: VariableFacts) -> bool:
        return bool(v.extra.get("is_private"))

    def find_methods(self, cls: SymbolFacts, name: str, access: Optional[SymbolFacts] = None) -> tuple[list[Method], bool]:
        """Methods named `name` visible on `cls` (own, then supertypes), with overridden ones dropped, and whether the
        supertype closure is incomplete (external or unresolved supertypes could add or override more)."""
        order = [cls, *self.ancestors(cls)[0]]
        found: list[Method] = []
        for c in order:
            for m in self.methods_of(c):
                if m.symbol.name != name or "constructor" in m.symbol.tags:
                    continue
                if c is not cls and access is not None and self.is_private(m.symbol) and self.top_of(c) != self.top_of(access):
                    continue                                          # private methods are not inherited
                if not any(self._same_signature(m, o) for o in found):
                    found.append(m)
        return found, self.incomplete(cls)

    def incomplete(self, cls: SymbolFacts) -> bool:
        """Could a supertype outside the repository (or an unresolved one) add members? A listed JDK supertype cannot add
        members beyond its known set (see `external_provider`); anything else can."""
        _, external, complete = self.ancestors(cls)
        return (not complete) or any(jdk_members(t.fqn or "") is None for t in external)

    def external_provider(self, cls: SymbolFacts, name: str) -> Optional[str]:
        """The listed JDK supertype of `cls` that declares method `name`, if any."""
        if name in OBJECT_METHODS:
            return "java.lang.Object" if self.ancestors(cls)[1] else None
        for t in self.ancestors(cls)[1]:
            members = jdk_members(t.fqn or "")
            if members is not None and name in members:
                return t.fqn
        return None

    @staticmethod
    def _same_signature(a: Method, b: Method) -> bool:
        norm = lambda ts: tuple(parse_type(t).name or t for t in ts)  # noqa: E731
        return a.arity == b.arity and norm(a.params) == norm(b.params)

    def constructors(self, cls: SymbolFacts) -> list[Method]:
        return [m for m in self.methods_of(cls) if "constructor" in m.symbol.tags]

    # ------------------------------------------------------------------ overload selection

    def applicable(self, m: Method, arg_types: list[JType], ctx: Ctx) -> Optional[int]:
        """None when `m` cannot take these arguments; otherwise a cost (0 exact ... higher = looser)."""
        n = len(arg_types)
        if m.varargs:
            if n < m.arity - 1:
                return None
        elif n != m.arity:
            return None
        cost = 0
        for i, a in enumerate(arg_types):
            if m.varargs and i >= m.arity - 1:
                pt = parse_type(m.params[-1])
                ptype = self._param_type(m, m.arity - 1, ctx, element=True) if not (n == m.arity and a.dims > 0) else self._param_type(m, m.arity - 1, ctx)
                cost += 3
            else:
                ptype = self._param_type(m, i, ctx)
            c = self._convertible(a, ptype)
            if c is None:
                return None
            cost += c
        return cost

    def _param_type(self, m: Method, i: int, ctx: Ctx, element: bool = False) -> JType:
        c = Ctx(self.file_of(m.owner), m.symbol, m.owner)
        t = self.of_text(m.params[i], c)
        return t.element() if element and t.dims else t

    def _convertible(self, a: JType, p: JType) -> Optional[int]:
        """Can an argument of type `a` be passed where `p` is declared (0 = identical)? None = no; unknown types accept."""
        if not a.is_known and a.kind != "NULL":
            return 1                                                 # nothing known about the argument
        if p.kind in ("UNKNOWN", "AMBIGUOUS", "TYPEVAR"):
            return 1
        if a.kind == "NULL":
            return 1 if p.kind != "PRIMITIVE" and p.dims >= 0 else None
        if a.dims != p.dims:
            return 1 if (p.kind == "EXTERNAL" and p.fqn == "java.lang.Object" and p.dims == 0) else None
        if a.kind == "PRIMITIVE" and p.kind == "PRIMITIVE":
            if a.name == p.name:
                return 0
            return 1 if p.name in WIDENING.get(a.name or "", ()) else None
        if a.kind == "PRIMITIVE":                                    # boxing
            box = BOXES.get(a.name or "")
            if p.kind == "EXTERNAL" and p.fqn in (f"java.lang.{box}", "java.lang.Object", "java.lang.Number", "java.lang.Comparable"):
                return 2
            return None
        if p.kind == "PRIMITIVE":                                    # unboxing
            inv = {v: k for k, v in BOXES.items()}
            if a.kind == "EXTERNAL" and a.fqn and a.fqn.startswith("java.lang.") and inv.get(a.fqn[10:]) in ([p.name] + [k for k, v in WIDENING.items() if p.name in v]):
                return 2
            return None
        if a.kind == "CLASS" and p.kind == "CLASS":
            if a.symbol.symbol_id == p.symbol.symbol_id:
                return 0
            return 1 if self.is_subtype(a.symbol, p.symbol) else None
        if a.kind == "EXTERNAL" and p.kind == "EXTERNAL":
            rel = ext_relation(a.fqn or "", p.fqn or "")
            return {"SAME": 0, "SUB": 1, "UNKNOWN": 1, "NOT": None}[rel]
        if a.kind == "CLASS" and p.kind == "EXTERNAL":
            return 1 if (p.fqn == "java.lang.Object" or ext_relation("", p.fqn or "") == "UNKNOWN") else 1
        if a.kind == "EXTERNAL" and p.kind == "CLASS":
            return None                                               # an external type is never a subtype of a repository class
        return None

    def select(self, cands: list[Method], arg_types: list[JType], ctx: Ctx) -> tuple[list[Method], bool]:
        """The overloads the compiler could pick for these arguments: ([the most specific applicable], all_args_known)."""
        known = all(a.is_known or a.kind == "NULL" for a in arg_types)
        scored = []
        for m in cands:
            c = self.applicable(m, arg_types, ctx)
            if c is not None:
                scored.append((c, m))
        if not scored:
            return [], known
        best = min(c for c, _ in scored)
        tier = [m for c, m in scored if c == best]
        if len(tier) > 1 and known:
            tier = self._most_specific(tier, ctx)
        return tier, known

    def _most_specific(self, ms: list[Method], ctx: Ctx) -> list[Method]:
        def narrower(pa: JType, pb: JType) -> bool:
            """pa is the same as or a proven subtype of pb."""
            if pa.dims != pb.dims:
                return False
            if pa.kind == "PRIMITIVE" and pb.kind == "PRIMITIVE":
                return pa.name == pb.name or pb.name in WIDENING.get(pa.name or "", ())
            if pa.kind == "CLASS" and pb.kind == "CLASS":
                return self.is_subtype(pa.symbol, pb.symbol)
            if pa.kind == "EXTERNAL" and pb.kind == "EXTERNAL":
                return ext_relation(pa.fqn or "", pb.fqn or "") in ("SAME", "SUB")
            if pa.kind == "CLASS" and pb.kind == "EXTERNAL":
                return pb.fqn == "java.lang.Object"
            return False

        def more_specific(a: Method, b: Method) -> bool:
            return a.arity == b.arity and all(narrower(self._param_type(a, i, ctx), self._param_type(b, i, ctx)) for i in range(a.arity))
        best = [m for m in ms if all(m is o or more_specific(m, o) for o in ms)]
        strictly = [m for m in best if not any(o is not m and more_specific(o, m) and not more_specific(m, o) for o in ms)]
        return strictly if len(strictly) == 1 else ms
