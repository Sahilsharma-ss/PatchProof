"""
Python call resolution, name-based part (design doc 08, sections 4.5 and 5; roadmap R3).

A call is resolved only through a proof path: the lexical scope chain (function scopes, class body only when the call
is directly in it, module, wildcard providers, builtins), an import binding, a module attribute, or an alias
assignment of one of those. A name that merely matches a definition elsewhere is never linked. Receivers that need a
type or a class hierarchy (`self.m()`, `x.m()` on an object, `Class.m()`, `super().m()`) are classes R4/R5 and
come out as UNRESOLVED(`unsupported_construct` / `untyped_receiver`), never as a guess.

Flow-insensitive on purpose: every binding of a name in a scope counts, so a name that is bound twice in one scope
is ambiguous or rebound rather than resolved by position.
"""
from __future__ import annotations

import ast
import builtins
import uuid
from collections import defaultdict
from dataclasses import replace
from typing import Optional

from ..layer import CallFacts, FileFacts, ImportFacts, LayerView, SymbolFacts
from ..types import Candidate, EvidenceBuilder, Resolution
from .classes import ClassGraph, Member, PROPERTY_DECORATORS
from .facts import bound_name, global_declarations, nonlocal_declarations
from .imports import MAX_DEPTH, PYTHON_VERSION, ImportResolver
from ..outcomes import Outcome, make_resolution

BUILTINS = frozenset(dir(builtins))                          # the server's Python (design doc 08, D12)
CLASS_TYPES = ("CLASS",)
FUNCTION_TYPES = ("FUNCTION", "METHOD")
WRITE_KINDS = ("GLOBAL_WRITE", "NONLOCAL_WRITE")             # assignments to an OUTER name: not local bindings
# Decorators that return the function (or an equivalent callable/class) unchanged for calling purposes. Any other
# decorator may replace the callable, so a call to such a function is INFERRED, never EXACT.
TRANSPARENT_DECORATORS = frozenset({"staticmethod", "classmethod", "abstractmethod", "lru_cache", "cache", "wraps",
                                    "dataclass", "total_ordering", "overload", "final", "contextmanager",
                                    "asynccontextmanager", "singledispatch"})


# How a receiver's type was established. Every one of these is an inference, never a proof, so a link through
# one of them is INFERRED with caveat `inferred_receiver_type`.
TYPED_HOW = frozenset({"annotation", "constructor_call", "return_annotation", "attribute_assignment", "assignment",
                       "property_return", "alias_assignment"})
TYPING_OPTIONAL = frozenset({"typing.Optional", "typing_extensions.Optional"})
TYPING_UNION = frozenset({"typing.Union", "typing_extensions.Union"})
TYPING_WRAPPERS = frozenset({"typing.Annotated", "typing.Final", "typing.ClassVar", "typing_extensions.Annotated",
                             "typing_extensions.Final", "typing_extensions.ClassVar"})


def dotted_parts(text: Optional[str]) -> Optional[list[str]]:
    """`a.b.c` -> ["a", "b", "c"] for a pure name chain, None for anything else (calls, subscripts, literals)."""
    if not text:
        return None
    try:
        node = ast.parse(text.strip(), mode="eval").body
    except (SyntaxError, ValueError):
        return None
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return parts[::-1]
    return None


def _unresolved(reason: str, method: str = "call") -> Outcome:
    return Outcome("UNRESOLVED", method, reason=reason)


class CallResolver:
    def __init__(self, view: LayerView, imports: ImportResolver):
        self.view = view
        self.imports = imports
        self._scopes: dict[uuid.UUID, dict[str, list]] = {}
        self._attr_stack: set[tuple] = set()
        self.classes = ClassGraph(view, lambda parts, file, scope, ev: self._eval_chain(parts, file, scope, ev, frozenset(), 0))

    # ------------------------------------------------------------------ public

    def resolve_all(self, files: Optional[set[uuid.UUID]] = None) -> dict[uuid.UUID, Resolution]:
        order = sorted((c for c in self.view.calls.values() if files is None or c.file_id in files), key=lambda c: (self.view.path_of(c.file_id), c.line or 0, str(c.call_id)))
        return {c.call_id: self.resolve(c) for c in order}

    def resolve(self, call: CallFacts) -> Resolution:
        file = self.view.files[call.file_id]
        ev = EvidenceBuilder("call").step("call", file=file.path, line=call.line, expr=call.callee_expr or call.called_name)
        ev.consulted(file.path, file.parse_status)
        out = self._callee(call, file, ev)
        out = self._as_call_target(out, ev)
        if file.parse_status == "PARTIAL":
            # lines were dropped while recovering this file: "not found" and "must be a builtin" are not trustworthy
            if (out.kind == "UNRESOLVED" and out.reason == "name_not_found") or (
                    out.kind == "EXTERNAL" and (out.external or {}).get("origin") == "builtin"):
                ev.step("partial_file", file=file.path)
                out = _unresolved("partial_file", out.method)
        return make_resolution(out, ev, links_files=False)

    # ------------------------------------------------------------------ the callee

    def _callee(self, call: CallFacts, file: FileFacts, ev: EvidenceBuilder) -> Outcome:
        if call.call_kind == "DYNAMIC" or not call.called_name or call.called_name == "<dynamic>":
            return _unresolved("dynamic_callee")
        symbol = self.view.symbols.get(call.source_symbol_id) if call.source_symbol_id else None
        lam = set(call.extra.get("lambda_params") or ()) | set(call.extra.get("comprehension_vars") or ())
        if call.call_kind == "NAME":
            if call.called_name in lam:
                ev.step("shadowed", name=call.called_name, by="lambda_parameter_or_comprehension_variable")
                return _unresolved("callable_value")
            return self._lookup(call.called_name, file, symbol, ev, frozenset(), 0)
        if call.call_kind == "ATTRIBUTE":
            if call.extra.get("is_super_call"):
                return self._super_call(call, symbol, ev)
            try:
                tree = ast.parse((call.receiver or "").strip(), mode="eval").body
            except (SyntaxError, ValueError):
                tree = None
            root = tree
            while isinstance(root, (ast.Attribute, ast.Call)):
                root = root.value if isinstance(root, ast.Attribute) else root.func
            if tree is None or not isinstance(root, ast.Name):
                ev.step("receiver", expr=(call.receiver or "")[:60], via="not_a_name_or_call_chain")
                return _unresolved("untyped_receiver")
            if root.id in lam:
                ev.step("shadowed", name=root.id, by="lambda_parameter_or_comprehension_variable")
                return _unresolved("untyped_receiver")
            value = self._eval_node(tree, file, symbol, ev, frozenset(), 0)
            return self._attr(value, call.called_name, ev, file)
        return _unresolved("unsupported_construct")

    def _eval_chain(self, parts: list[str], file: FileFacts, symbol: Optional[SymbolFacts], ev: EvidenceBuilder,
                    visiting: frozenset, depth: int) -> Outcome:
        value = self._lookup(parts[0], file, symbol, ev, visiting, depth)
        for attr in parts[1:]:
            value = self._attr(value, attr, ev, file)
        return value

    # ------------------------------------------------------------------ names: the scope chain

    def _chain(self, symbol: Optional[SymbolFacts]) -> list[SymbolFacts]:
        out = []
        while symbol is not None:
            out.append(symbol)
            symbol = self.view.symbols.get(symbol.parent_id) if symbol.parent_id else None
        return out

    def _scope_bindings(self, node: SymbolFacts) -> dict[str, list]:
        cached = self._scopes.get(node.symbol_id)
        if cached is not None:
            return cached
        b: dict[str, list] = defaultdict(list)
        is_class = node.type in CLASS_TYPES
        if not is_class:
            for p in self.view.parameters.get(node.symbol_id, ()):
                b[p.name].append(("param", p))
        for child in self.view.children.get(node.symbol_id, ()):
            if child.type in FUNCTION_TYPES or child.type in CLASS_TYPES:
                b[child.name].append(("def", child))
        for v in self.view.variables_by_symbol.get(node.symbol_id, ()):
            if v.kind in WRITE_KINDS or v.scope != ("CLASS" if is_class else "LOCAL"):
                continue
            b[v.name].append(("var", v))
        for imp in self.view.imports_by_file.get(node.file_id, ()):
            if imp.scope == node.qualified_name and not imp.is_type_checking and not imp.is_star and bound_name(imp):
                b[bound_name(imp)].append(("import", imp))
        self._scopes[node.symbol_id] = b
        return b

    def _lookup(self, name: str, file: FileFacts, symbol: Optional[SymbolFacts], ev: EvidenceBuilder,
                visiting: frozenset, depth: int) -> Outcome:
        if depth > MAX_DEPTH:
            return _unresolved("depth_limit")
        for i, node in enumerate(self._chain(symbol)):
            if node.type in CLASS_TYPES and i != 0:
                continue                                        # a class body is not visible to code nested in it
            if name in global_declarations(node):
                break                                           # `global name`: the module binding
            if name in nonlocal_declarations(node):
                continue                                        # `nonlocal name`: an enclosing function's binding
            bs = self._scope_bindings(node).get(name)
            if bs:
                label = "class_body" if node.type in CLASS_TYPES else ("local" if i == 0 else "enclosing")
                return self._bindings(name, bs, file, node, label, ev, visiting, depth)
        ns = self.imports.namespace(file)
        bs = ns.bindings(name)
        if bs:
            return self._bindings(name, bs, file, None, "module", ev, visiting, depth)
        unknown = False
        if ns.stars:
            found = self.imports._from_stars(file, name, ev, 0)
            if found.kind != "NOTFOUND":
                ev.step("scope", scope="module", name=name, via="wildcard_import")
                return replace(found, method="wildcard_import") if found.kind == "LINK" else found
            unknown = found.unknown_wildcard
        if unknown:
            ev.step("scope", scope="module", name=name, via="unknown_wildcard_import")
            return _unresolved("wildcard_unknown")
        if name in BUILTINS:
            ev.step("scope", scope="builtins", name=name)
            return Outcome("EXTERNAL", "builtin", external={"module": "builtins", "origin": "builtin", "qualname": name,
                                                            "python": PYTHON_VERSION})
        ev.step("scope", name=name, via="not_bound_anywhere")
        return _unresolved("name_not_found")

    def _bindings(self, name, bs, file, node, label, ev, visiting, depth) -> Outcome:
        scope = node.qualified_name if node else "module"
        if len(bs) == 1:
            return self._single(name, bs[0], file, node, label, scope, ev, visiting, depth)
        kinds = {k for k, _ in bs}
        if kinds <= {"var", "param"}:
            typed = self._typed_bindings(bs, file, node, visiting, depth)
            if typed is not None:
                ev.step("scope", scope=scope, name=name, via="typed_bindings", count=len(bs))
                return typed
        ev.step("rebound", scope=scope, name=name, count=len(bs))
        if kinds == {"def"}:
            return Outcome("AMBIGUOUS", "call", reason="conditional_definitions",
                           candidates=[Candidate(symbol_id=s.symbol_id, reason=f"line:{s.start_line}") for _, s in bs])
        if kinds == {"import"}:
            subs = [self._import_value(i, file, EvidenceBuilder("x")) for _, i in bs]
            keys = {(o.kind, o.symbol_id, o.file_id, (o.external or {}).get("qualname")) for o in subs}
            if len(keys) == 1 and subs[0].kind in ("LINK", "EXTERNAL"):
                ev.caveat("multiple_equal_bindings")
                return self._single(name, bs[0], file, node, label, scope, ev, visiting, depth)
            if all(o.kind == "LINK" and o.symbol_id for o in subs):
                return Outcome("AMBIGUOUS", "call", reason="multiple_providers",
                               candidates=[Candidate(symbol_id=o.symbol_id) for o in subs])
        return _unresolved("rebound")

    def _single(self, name, binding, file, node, label, scope, ev, visiting, depth) -> Outcome:
        kind, fact = binding
        if kind == "def":
            ev.step("scope", scope=scope, name=name, via="definition", line=fact.start_line)
            for d in fact.decorators:
                base = d.split("(")[0].split(".")[-1].strip()
                if base not in TRANSPARENT_DECORATORS:
                    ev.downgrade(f"decorated:{base[:30]}")
            method = {"local": "local_def", "enclosing": "enclosing_def", "module": "module_def",
                      "class_body": "class_body_def"}[label]
            return Outcome("LINK", method, file_id=fact.file_id, symbol_id=fact.symbol_id, member_kind="symbol")
        if kind == "param":
            ev.step("scope", scope=scope, name=name, via="parameter")
            owner = self.view.symbols.get(node.parent_id) if node is not None and node.parent_id else None
            if (node is not None and node.type == "METHOD" and fact.position == 0 and "staticmethod" not in node.tags
                    and owner is not None and owner.type in CLASS_TYPES):
                is_cls = "classmethod" in node.tags or node.name in ("__new__", "__init_subclass__", "__class_getitem__")
                ev.step("receiver", via="cls" if is_cls else "self", cls=owner.qualified_name)
                return Outcome("LINK", "self_param", file_id=owner.file_id, symbol_id=owner.symbol_id,
                               member_kind="class" if is_cls else "instance")
            typed = self._typed_bindings([binding], file, node, visiting, depth)
            return typed if typed is not None else _unresolved("callable_value")
        if kind == "var":
            return self._variable(name, fact, file, node, scope, ev, visiting, depth)
        ev.step("scope", scope=scope, name=name, via="import", line=fact.line)
        return self._import_value(fact, file, ev)

    def _variable(self, name, var, file, node, scope, ev, visiting, depth) -> Outcome:
        ev.step("scope", scope=scope, name=name, via="variable", line=var.line)
        if var.kind == "ANNOTATED" and var.type_hint:                      # a declared type wins over the value
            typed = self._typed_bindings([("var", var)], file, node, visiting, depth)
            if typed is not None:
                return typed
        parts = dotted_parts(var.value) if var.kind in ("ASSIGN", "ANNOTATED") else None
        if parts is not None:
            key = (file.file_id, node.symbol_id if node else None, name)
            if key in visiting:
                return _unresolved("cycle")
            ev.step("alias", name=name, of=".".join(parts))
            value = self._eval_chain(parts, file, node, ev, visiting | {key}, depth + 1)
            if value.kind in ("LINK", "EXTERNAL", "AMBIGUOUS", "INSTANCES"):
                ev.downgrade("alias_assignment")
                return replace(value, method="alias_assignment") if value.kind in ("LINK", "INSTANCES") else value
            if value.reason in ("cycle", "depth_limit", "unsupported_construct"):
                return value
        typed = self._typed_bindings([("var", var)], file, node, visiting, depth)
        return typed if typed is not None else _unresolved("callable_value")

    def _import_value(self, imp: ImportFacts, file: FileFacts, ev: EvidenceBuilder) -> Outcome:
        out, sub = self.imports.bound_value(imp)
        ev.merge(sub)
        if out.kind == "UNRESOLVED" and out.reason != "import_unresolved":
            # the name is bound by an import that did not resolve; the import's own reason stays in the evidence
            ev.step("import_failed", reason=out.reason)
            return _unresolved("import_unresolved", "import_from")
        if out.kind == "AMBIGUOUS" and out.candidates and all(c.file_id for c in out.candidates) and imp.name not in (None, "*"):
            return self._member_over_files(out, imp.name, ev)           # `from m import n` with an ambiguous module `m`
        return replace(out, method="import_from") if out.kind == "LINK" else out

    # ------------------------------------------------------------------ attributes of what a name denotes

    def _attr(self, value: Outcome, attr: str, ev: EvidenceBuilder, file: FileFacts) -> Outcome:
        if value.kind in ("LINK", "INSTANCES") and value.member_kind == "instance" and value.method in TYPED_HOW:
            names = [self.view.symbols[value.symbol_id].qualified_name] if value.kind == "LINK" else \
                [self.view.symbols[c.symbol_id].qualified_name for c in value.candidates]
            ev.downgrade("inferred_receiver_type")
            ev.step("receiver_type", via=value.method, cls=names[:4] if len(names) > 1 else names[0])
        if value.kind == "INSTANCES":
            return self._union_member(value, attr, ev)
        if value.kind == "LINK":
            if value.member_kind == "module":
                f = self.view.files[value.file_id]
                ev.consulted(f.path, f.parse_status)
                out = self.imports.module_member(f, attr, ev)
                if out.kind == "UNRESOLVED" and out.reason == "member_not_found":
                    sub = self.imports.submodule(f, attr)
                    if sub is not None:
                        ev.step("submodule", name=attr, file=sub.path).consulted(sub.path, sub.parse_status)
                        if not self._imports_submodule(file, f, attr):
                            ev.downgrade("submodule_attribute")       # nothing in THIS file imports `pkg.attr`
                        return Outcome("LINK", "module_attr", file_id=sub.file_id, member_kind="module")
                return replace(out, method="module_attr") if out.kind == "LINK" else out
            if value.member_kind in ("instance", "class"):
                return self._class_member(self.view.symbols[value.symbol_id], attr, ev, value.member_kind)
            if value.member_kind == "symbol":
                sym = self.view.symbols[value.symbol_id]
                if sym.type in CLASS_TYPES:
                    return self._class_member(sym, attr, ev, "named_class")
                ev.step("pending", why="attribute_of_a_function")
                return _unresolved("unsupported_construct")
            return _unresolved("untyped_receiver")                     # an attribute of a variable's value
        if value.kind == "EXTERNAL":
            ext = dict(value.external or {})
            ext["qualname"] = f"{ext.get('qualname', '')}.{attr}".lstrip(".")
            ext["is_module"] = False                                   # an attribute of a module may be anything
            return Outcome("EXTERNAL", value.method, external=ext)
        if value.kind == "AMBIGUOUS":
            if value.candidates and all(c.file_id for c in value.candidates):
                return self._member_over_files(value, attr, ev)
            ev.step("pending", why="attribute_of_ambiguous_symbols")
            return _unresolved("unsupported_construct")
        # a name whose value could not be typed (a parameter, or a variable with several or untypable bindings)
        return _unresolved("untyped_receiver") if value.reason in ("callable_value", "rebound") else value

    def _imports_submodule(self, file: FileFacts, package: FileFacts, attr: str) -> bool:
        """True when `file` itself runs `import <package>.<attr>[...]`, which is what makes `package.attr` an attribute."""
        names = {f"{e.name}.{attr}" for e in self.imports.index.entries_of(package.file_id)}
        return any(i.name is None and i.scope == "MODULE" and any(i.module == n or i.module.startswith(n + ".") for n in names)
                   for i in self.view.imports_by_file.get(file.file_id, ()))

    def _member_over_files(self, ambiguous: Outcome, name: str, ev: EvidenceBuilder) -> Outcome:
        """A name that may refer to one of several modules: look the member up in each candidate module."""
        found: dict[uuid.UUID, Outcome] = {}
        for c in ambiguous.candidates:
            f = self.view.files[c.file_id]
            out = self.imports.module_member(f, name, EvidenceBuilder("x"))
            if out.kind == "LINK" and out.symbol_id is not None:
                found[out.symbol_id] = out
        ev.step("modules", candidates=len(ambiguous.candidates), providing=len(found), name=name)
        if len(found) >= 2:
            return Outcome("AMBIGUOUS", "call", reason=ambiguous.reason or "multiple_roots",
                           candidates=[Candidate(symbol_id=s) for s in found])
        if len(found) == 1:
            ev.downgrade("one_of_several_modules_provides_it")
            return replace(next(iter(found.values())), method="module_attr")
        return _unresolved("member_not_found")

    # ------------------------------------------------------------------ static types of receivers (R5)
    #
    # Small, flow-insensitive, and explicit about being an inference: a type comes from a declared annotation, from
    # `x = C(...)`, from a function's return annotation, or from every assignment to `self.a`. All bindings of a name
    # in a scope must be typed; one unknown binding makes the whole name unknown. No type is ever derived from method
    # names, argument counts or attribute usage.

    def _instances(self, classes: list[SymbolFacts], how: str) -> Outcome:
        uniq = sorted({c.symbol_id: c for c in classes}.values(),
                      key=lambda c: (self.view.path_of(c.file_id), c.start_line, c.qualified_name))
        if len(uniq) == 1:
            c = uniq[0]
            return Outcome("LINK", how, file_id=c.file_id, symbol_id=c.symbol_id, member_kind="instance")
        return Outcome("INSTANCES", how, member_kind="instance", candidates=[Candidate(symbol_id=c.symbol_id) for c in uniq])

    def _classes_of(self, value: Outcome) -> Optional[list[SymbolFacts]]:
        if value.kind == "LINK" and value.member_kind == "instance" and value.symbol_id is not None:
            return [self.view.symbols[value.symbol_id]]
        if value.kind == "INSTANCES":
            return [self.view.symbols[c.symbol_id] for c in value.candidates]
        return None

    def _typed_bindings(self, bindings, file: FileFacts, node: Optional[SymbolFacts], visiting: frozenset,
                        depth: int) -> Optional[Outcome]:
        """The instance type of a name when EVERY binding of it in the scope is typed; None otherwise."""
        classes: list[SymbolFacts] = []
        hows: list[str] = []
        for kind, fact in bindings:
            if kind not in ("var", "param"):
                return None
            t = self._binding_types(kind, fact, file, node, visiting, depth)
            if t is None:
                return None
            classes.extend(t[0])
            hows.append(t[1])
        if not classes:
            return None
        return self._instances(classes, hows[0] if len(set(hows)) == 1 else "assignment")

    def _binding_types(self, kind: str, fact, file: FileFacts, node: Optional[SymbolFacts], visiting: frozenset,
                       depth: int) -> Optional[tuple[list[SymbolFacts], str]]:
        if depth > MAX_DEPTH:
            return None
        if kind == "param":
            if not fact.type_hint:
                return None
            scope = self.view.symbols.get(node.parent_id) if node is not None and node.parent_id else None
            classes = self._annotation_classes(fact.type_hint, file, scope, visiting, depth)
            return (classes, "annotation") if classes else None
        return self._var_types(fact, file, node, visiting, depth)

    def _var_types(self, v, file: FileFacts, node: Optional[SymbolFacts], visiting: frozenset,
                   depth: int) -> Optional[tuple[list[SymbolFacts], str]]:
        if depth > MAX_DEPTH:
            return None
        if v.kind == "ANNOTATED" and v.type_hint:
            classes = self._annotation_classes(v.type_hint, file, node, visiting, depth)
            if classes:
                return classes, "annotation"
        if v.kind not in ("ASSIGN", "ANNOTATED"):
            return None                                       # loop / with / except / unpack / augmented targets
        value = (v.value or "").strip()
        if value == "None":
            return [], "none"                                 # NoneType contributes no class (an Optional attribute)
        sink = EvidenceBuilder("x")
        if v.value_callee:
            parts = dotted_parts(v.value_callee)
            if parts is None:
                return None
            callee = self._eval_chain(parts, file, node, sink, visiting, depth + 1)
            return self._call_result_types(callee, depth)
        parts = dotted_parts(value)
        if parts is not None:
            got = self._eval_chain(parts, file, node, sink, visiting, depth + 1)
            classes = self._classes_of(got)
            if classes:
                return classes, "assignment"
        return None

    def _call_result_types(self, callee: Outcome, depth: int = 0) -> Optional[tuple[list[SymbolFacts], str]]:
        """What calling `callee` produces: an instance of a class, or whatever a function's return annotation says."""
        if callee.kind != "LINK" or callee.symbol_id is None or callee.member_kind not in ("symbol", "class"):
            return None
        sym = self.view.symbols[callee.symbol_id]
        if sym.type in CLASS_TYPES:
            return [sym], "constructor_call"
        if sym.type in FUNCTION_TYPES and sym.return_type:
            file = self.view.files[sym.file_id]
            scope = self.view.symbols.get(sym.parent_id) if sym.parent_id else None
            classes = self._annotation_classes(sym.return_type, file, scope, frozenset(), depth)
            if classes:
                return classes, "return_annotation"
        return None

    def _annotation_classes(self, text: str, file: FileFacts, scope: Optional[SymbolFacts], visiting: frozenset,
                            depth: int) -> Optional[list[SymbolFacts]]:
        """The internal classes an annotation names (None when any part is not a plain internal class)."""
        try:
            node = ast.parse(text.strip(), mode="eval").body
        except (SyntaxError, ValueError):
            return None
        out = self._ann_node(node, file, scope, visiting, depth, False)
        return out or None

    def _ann_node(self, node: ast.AST, file, scope, visiting, depth, quoted: bool) -> Optional[list[SymbolFacts]]:
        if depth > MAX_DEPTH:
            return None
        if isinstance(node, ast.Constant):
            if node.value is None:
                return []
            if isinstance(node.value, str) and not quoted:                  # a string annotation: parse it once
                try:
                    return self._ann_node(ast.parse(node.value.strip(), mode="eval").body, file, scope, visiting, depth + 1, True)
                except (SyntaxError, ValueError):
                    return None
            return None
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):  # A | B
            left = self._ann_node(node.left, file, scope, visiting, depth + 1, quoted)
            right = self._ann_node(node.right, file, scope, visiting, depth + 1, quoted)
            return None if left is None or right is None else left + right
        if isinstance(node, (ast.Name, ast.Attribute)):
            parts = dotted_parts(ast.unparse(node))
            if parts is None:
                return None
            got = self._eval_chain(parts, file, scope, EvidenceBuilder("x"), visiting, depth + 1)
            if got.kind == "LINK" and got.member_kind == "symbol" and got.symbol_id is not None:
                sym = self.view.symbols[got.symbol_id]
                return [sym] if sym.type in CLASS_TYPES else None
            return None
        if isinstance(node, ast.Subscript):
            head = dotted_parts(ast.unparse(node.value))
            if head is None:
                return None
            got = self._eval_chain(head, file, scope, EvidenceBuilder("x"), visiting, depth + 1)
            qual = (got.external or {}).get("qualname") if got.kind == "EXTERNAL" else None
            inner = node.slice
            if qual in TYPING_OPTIONAL:
                return self._ann_node(inner, file, scope, visiting, depth + 1, quoted)
            if qual in TYPING_UNION:
                elts = inner.elts if isinstance(inner, ast.Tuple) else [inner]
                parts_out: list[SymbolFacts] = []
                for e in elts:
                    r = self._ann_node(e, file, scope, visiting, depth + 1, quoted)
                    if r is None:
                        return None
                    parts_out += r
                return parts_out
            if qual in TYPING_WRAPPERS:
                first = inner.elts[0] if isinstance(inner, ast.Tuple) and inner.elts else inner
                return self._ann_node(first, file, scope, visiting, depth + 1, quoted)
            return None                                                      # list[C], dict[...], Callable[...]: not an instance of C
        return None

    def _attribute_value(self, cls: SymbolFacts, attr: str) -> Optional[Outcome]:
        """Type of `self.attr` when EVERY assignment to it in the proven classes of `cls`'s MRO is typed."""
        key = (cls.symbol_id, attr)
        if key in self._attr_stack:
            return None
        mro = self.classes.mro(cls)
        assignments = []
        for n in mro.nodes:
            if n.kind != "class":
                continue
            c = self.view.symbols[n.symbol_id]
            assignments += [(v, c) for v in self.view.variables_by_symbol.get(c.symbol_id, ()) if v.scope == "CLASS" and v.name == attr]
            for m in self.view.children.get(c.symbol_id, ()):
                if m.type == "METHOD":
                    assignments += [(v, m) for v in self.view.variables_by_symbol.get(m.symbol_id, ())
                                    if v.scope in ("INSTANCE", "CLASS") and v.name == attr]
        if not assignments:
            return None
        self._attr_stack.add(key)
        try:
            classes: list[SymbolFacts] = []
            for v, scope_node in assignments:
                got = self._var_types(v, self.view.files[scope_node.file_id], scope_node, frozenset(), 0)
                if got is None:
                    return None
                classes += got[0]
        finally:
            self._attr_stack.discard(key)
        return self._instances(classes, "attribute_assignment") if classes else None

    def _property_value(self, m: Member) -> Optional[Outcome]:
        if m.symbol is None or not m.symbol.return_type:
            return None
        file = self.view.files[m.symbol.file_id]
        scope = self.view.symbols.get(m.symbol.parent_id) if m.symbol.parent_id else None
        classes = self._annotation_classes(m.symbol.return_type, file, scope, frozenset(), 0)
        return self._instances(classes, "property_return") if classes else None

    def _eval_node(self, node: ast.AST, file: FileFacts, symbol: Optional[SymbolFacts], ev: EvidenceBuilder,
                   visiting: frozenset, depth: int) -> Outcome:
        """The static value of a receiver expression: a name chain, or calls and attributes on top of one."""
        if depth > MAX_DEPTH:
            return _unresolved("depth_limit")
        if isinstance(node, (ast.Name, ast.Attribute)):
            parts = dotted_parts(ast.unparse(node))
            if parts is not None:
                return self._eval_chain(parts, file, symbol, ev, visiting, depth)
        if isinstance(node, ast.Attribute):
            return self._attr(self._eval_node(node.value, file, symbol, ev, visiting, depth + 1), node.attr, ev, file)
        if isinstance(node, ast.Call):
            callee = self._eval_node(node.func, file, symbol, ev, visiting, depth + 1)
            got = self._call_result_types(callee, depth)
            if got is None:
                ev.step("receiver", via="call_result_type_unknown")
                return _unresolved("untyped_receiver")
            classes, how = got
            if callee.member_kind == "class":                                # `cls(...)`: maybe a subclass
                ev.downgrade("runtime_class_may_be_subclass")
            return self._instances(classes, how)
        return _unresolved("untyped_receiver")

    def _union_member(self, value: Outcome, attr: str, ev: EvidenceBuilder) -> Outcome:
        """`attr` on a value that is an instance of one of several classes: only what every possibility settles."""
        found: dict[uuid.UUID, tuple[Outcome, EvidenceBuilder]] = {}
        blocking: Optional[str] = None
        classes = self._classes_of(value) or []
        for cls in classes:
            sub = EvidenceBuilder("x")
            out = self._class_member(cls, attr, sub, "instance")
            if out.kind == "LINK" and out.symbol_id is not None:
                found[out.symbol_id] = (out, sub)
            elif out.kind == "UNRESOLVED" and out.reason == "member_not_found":
                continue                                              # that class has no such member: that path cannot succeed
            elif out.kind == "EXTERNAL" or out.kind == "AMBIGUOUS" or out.kind == "UNRESOLVED":
                blocking = blocking or (out.reason if out.kind != "EXTERNAL" else "external_base")
        ev.step("union", classes=[c.qualified_name for c in classes][:6], providing=len(found), name=attr)
        if blocking:
            return _unresolved(blocking)
        if len(found) >= 2:
            return Outcome("AMBIGUOUS", "call", reason="union_type", candidates=[Candidate(symbol_id=s) for s in found])
        if len(found) == 1:
            out, sub = next(iter(found.values()))
            ev.merge(sub)
            ev.downgrade("union_member_in_one_class")
            return out
        return _unresolved("member_not_found")

    # ------------------------------------------------------------------ what the call means

    def _as_call_target(self, out: Outcome, ev: EvidenceBuilder) -> Outcome:
        """A callee value -> the outcome of the CALL: the called symbol, an external, or why not."""
        if out.kind == "INSTANCES":
            ev.step("callee", via="instance_is_called")
            return _unresolved("callable_value")
        if out.kind == "LINK":
            if out.member_kind == "instance":
                ev.step("callee", via="instance_is_called")
                return _unresolved("callable_value")                  # calling an instance runs its __call__
            if out.member_kind in ("symbol", "class") and out.symbol_id is not None:
                sym = self.view.symbols[out.symbol_id]
                f = self.view.files[sym.file_id]
                ev.consulted(f.path, f.parse_status).target_key(f.path, sym.qualified_name)
                if sym.type in CLASS_TYPES:
                    self._constructor_evidence(sym, ev)
                    if out.member_kind == "class":
                        ev.downgrade("runtime_class_may_be_subclass")      # `cls(...)`: the class may be a subclass
                    return Outcome("LINK", "constructor", file_id=sym.file_id, symbol_id=sym.symbol_id, member_kind="symbol")
                return Outcome("LINK", out.method, file_id=sym.file_id, symbol_id=sym.symbol_id, member_kind="symbol")
            if out.member_kind == "module":
                ev.step("callee", via="module_object")
                return _unresolved("unsupported_construct")
            return _unresolved("callable_value")
        if out.kind == "EXTERNAL":
            if (out.external or {}).get("is_module"):
                ev.step("callee", via="module_object")
                return _unresolved("unsupported_construct")                 # a module is not callable
            return replace(out, method=(out.external or {}).get("origin", "external"))
        return out

    # ------------------------------------------------------------------ classes: members, constructors, super

    def _constructor_evidence(self, cls: SymbolFacts, ev: EvidenceBuilder) -> None:
        """`C(...)` links to the class; its `__init__` (found through the MRO) is recorded, not the target (D1)."""
        kind, init = self.classes.init_of(cls)
        if kind == "explicit":
            ev.step("init", via="mro", qualified_name=init.qualified_name, line=init.start_line)
            ev.detail(init=init.qualified_name)
        else:
            ev.step("init", via=kind)
        if self.classes.metaclass(cls):
            ev.downgrade("metaclass")                                       # the metaclass may change what a call builds

    def _class_member(self, cls: SymbolFacts, attr: str, ev: EvidenceBuilder, mode: str, skip: int = 0) -> Outcome:
        """
        Attribute `attr` of a class object (`Class.attr`, `cls.attr`), of an instance (`self.attr`) or of what
        `super()` sees. `named_class` is proven by lookup; the others depend on the runtime class, which may be a
        subclass, so they are INFERRED and list the subclasses that override the name.
        """
        mro = self.classes.mro(cls)
        ev.step("mro", cls=cls.qualified_name, **self.classes.describe(mro))
        m = self.classes.lookup(cls, attr, skip=skip)
        if mode != "named_class":
            # Which subclasses override the name is NOT stored here: it depends on files that import this one, so a
            # stored list would go stale without this file changing. It is derivable from the OVERRIDES edges.
            ev.downgrade("runtime_class_may_be_subclass" if mode != "super" else "super_follows_runtime_mro")
        f = self.view.files[cls.file_id]
        ev.consulted(f.path, f.parse_status)
        for c in m.caveats:
            ev.downgrade(c)
        if m.kind == "FOUND":
            sym, owner = m.symbol, m.owner
            of = self.view.files[sym.file_id]
            ev.consulted(of.path, of.parse_status)
            ev.step("member", cls=owner.qualified_name, name=attr, line=sym.start_line)
            for d in sym.decorators:
                base = d.split("(")[0].split(".")[-1].strip()
                if base not in TRANSPARENT_DECORATORS:
                    ev.downgrade(f"decorated:{base[:30]}")
            if mode == "named_class" and self.classes.metaclass(cls):
                ev.downgrade("metaclass")
            method = {"named_class": "static_class_call", "super": "super_method", "class": "cls_method"}.get(
                mode, "self_method")
            if owner.symbol_id != cls.symbol_id and mode != "super":
                method = "inherited_method"
            return Outcome("LINK", method, file_id=sym.file_id, symbol_id=sym.symbol_id, member_kind="symbol")
        if m.kind in ("PROPERTY", "DATA"):
            ev.step("member", name=attr, via="property" if m.kind == "PROPERTY" else "data_attribute")
            typed = self._property_value(m) if m.kind == "PROPERTY" else self._attribute_value(cls, attr)
            return typed if typed is not None else _unresolved("callable_value")
        if m.kind == "AMBIGUOUS":
            return Outcome("AMBIGUOUS", "call", reason="conditional_definitions",
                           candidates=[Candidate(symbol_id=s.symbol_id, reason=f"line:{s.start_line}") for s in m.candidates])
        if m.kind == "EXTERNAL":
            ev.step("member", name=attr, via="external_base", base=m.external.qualname)
            return _unresolved("external_base")
        if m.kind == "INCOMPLETE":
            ev.step("member", name=attr, via="mro_not_fully_known")
            return _unresolved("mro_incomplete")
        if m.kind == "OBJECT":
            return Outcome("EXTERNAL", "builtin", external={"module": "builtins", "origin": "builtin",
                                                            "qualname": f"object.{attr}", "python": PYTHON_VERSION})
        ev.step("member", name=attr, via="not_found_in_mro")
        return _unresolved("member_not_found")

    def _super_call(self, call: CallFacts, symbol: Optional[SymbolFacts], ev: EvidenceBuilder) -> Outcome:
        """`super().m(...)`: `m` looked up in the enclosing class's MRO after the class itself."""
        method = next((n for n in self._chain(symbol) if n.type == "METHOD"), None)
        owner = self.view.symbols.get(method.parent_id) if method is not None and method.parent_id else None
        if owner is None or owner.type not in CLASS_TYPES:
            ev.step("super", via="outside_a_method")
            return _unresolved("unsupported_construct")
        receiver = (call.receiver or "").replace(" ", "")
        if receiver != "super()" and not receiver.startswith(f"super({owner.name},"):
            ev.step("super", via="explicit_class_is_not_the_enclosing_class")
            return _unresolved("unsupported_construct")
        ev.step("receiver", via="super", cls=owner.qualified_name)
        return self._class_member(owner, call.called_name, ev, "super", skip=1)
