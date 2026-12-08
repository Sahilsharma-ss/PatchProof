"""
Declarations and scope lookup for JavaScript (the only place that knows how a JavaScript name is bound).

A name used in a function can be declared in the function itself (parameter, nested function or class, local
variable, local `require`), in an enclosing function, or at module level (top-level function or class, import,
module variable). The extractor does not give block ranges, so a name declared at MORE THAN ONE place (a callback
parameter or a block-level `const` that hides a module name, a function declared twice) cannot be pinned to one
declaration at a given call site. The rule is deliberately conservative:

  * exactly one declaration along the scope chain                       -> that declaration
  * several, and the nearest scope declares only a PARAMETER of the name -> the parameter (it hides the whole body)
  * several, all function/class declarations in one scope                -> conditional definitions (finite, ambiguous)
  * otherwise                                                           -> rebound: never pick one
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Optional

from ..layer import FileFacts, ImportFacts, LayerView, ParameterFacts, SymbolFacts, VariableFacts


def binding_name(imp: ImportFacts) -> Optional[str]:
    """The local name an import row binds in its scope, None when it binds nothing (re-export, side effect, import())."""
    kind = imp.extra.get("kind")
    if kind in ("reexport", "dynamic"):
        return None
    if imp.name in ("*", "default", None):
        return imp.alias or None
    return imp.alias or imp.name


@dataclass(frozen=True)
class Decl:
    kind: str                                   # symbol | import | variable | param
    level: int                                  # 0 = innermost function, ..., len(chain) = module
    symbol: Optional[SymbolFacts] = None
    imp: Optional[ImportFacts] = None
    var: Optional[VariableFacts] = None
    param: Optional[ParameterFacts] = None


@dataclass
class Lookup:
    kind: str                                   # NONE | ONE | PARAM | CONDITIONAL | REBOUND
    decl: Optional[Decl] = None
    decls: tuple[Decl, ...] = ()


@dataclass
class FileScope:
    symbols: dict[str, list[SymbolFacts]] = field(default_factory=dict)       # module-level functions / classes
    imports: dict[str, list[ImportFacts]] = field(default_factory=dict)       # module-level bindings
    variables: dict[str, list[VariableFacts]] = field(default_factory=dict)   # module-level variables
    star_reexports: list[ImportFacts] = field(default_factory=list)
    named_reexports: dict[str, list[ImportFacts]] = field(default_factory=dict)   # exported name -> re-export rows


class Scopes:
    #: symbol types that are declarations of a name at module level / inside a function (a language adds its own)
    module_symbol_types: tuple[str, ...] = ("FUNCTION", "CLASS", "METHOD")
    local_symbol_types: tuple[str, ...] = ("FUNCTION", "CLASS")

    def __init__(self, view: LayerView):
        self.view = view
        self._files: dict[uuid.UUID, FileScope] = {}
        self._local_imports: dict[uuid.UUID, dict[str, dict[str, list[ImportFacts]]]] = {}

    # ------------------------------------------------------------------ module level

    def file(self, f: FileFacts) -> FileScope:
        fs = self._files.get(f.file_id)
        if fs is None:
            fs = self._files[f.file_id] = self._build(f)
        return fs

    def _build(self, f: FileFacts) -> FileScope:
        fs = FileScope()
        for s in self.view.symbols_by_file.get(f.file_id, ()):
            if s.parent_id is None and s.qualified_name == s.name and s.type in self.module_symbol_types:
                fs.symbols.setdefault(s.name, []).append(s)
        bound_lines: set[tuple[str, int]] = set()
        for imp in self.view.imports_by_file.get(f.file_id, ()):
            kind = imp.extra.get("kind")
            if kind == "reexport":
                if imp.name == "*" and not imp.alias:
                    fs.star_reexports.append(imp)
                else:
                    exported = imp.alias or imp.name
                    if exported:
                        fs.named_reexports.setdefault(exported, []).append(imp)
                continue
            if imp.scope != "MODULE":
                continue
            name = binding_name(imp)
            if name:
                fs.imports.setdefault(name, []).append(imp)
                bound_lines.add((name, imp.line or 0))
        seen: set[tuple] = set()
        for v in self.view.variables_by_file.get(f.file_id, ()):
            key = (v.name, v.line or 0, v.kind, v.value)
            if v.symbol_id is None and v.scope in ("GLOBAL", None) and (v.name, v.line or 0) not in bound_lines \
                    and key not in seen:                    # the same declaration stored twice is still one declaration
                seen.add(key)
                fs.variables.setdefault(v.name, []).append(v)
        return fs

    def local_imports(self, f: FileFacts) -> dict[str, dict[str, list[ImportFacts]]]:
        """Imports (require / import()) bound inside functions: qualified function name -> name -> rows."""
        cache = self._local_imports.get(f.file_id)
        if cache is None:
            cache = {}
            for imp in self.view.imports_by_file.get(f.file_id, ()):
                if imp.scope != "MODULE" and imp.extra.get("kind") != "reexport":
                    name = binding_name(imp)
                    if name:
                        cache.setdefault(imp.scope, {}).setdefault(name, []).append(imp)
            self._local_imports[f.file_id] = cache
        return cache

    # ------------------------------------------------------------------ lookup

    def chain(self, owner: Optional[SymbolFacts]) -> list[SymbolFacts]:
        """The function symbols a name can be declared in, innermost first (classes are not scopes for free names)."""
        out: list[SymbolFacts] = []
        s = owner
        while s is not None:
            if s.type != "CLASS":
                out.append(s)
            s = self.view.symbols.get(s.parent_id) if s.parent_id else None
        return out

    def lookup(self, name: str, f: FileFacts, owner: Optional[SymbolFacts], space: str = "value") -> Lookup:
        decls: list[Decl] = []
        chain = self.chain(owner)
        local_imps = self.local_imports(f)
        for level, fn in enumerate(chain):
            for p in self.view.parameters.get(fn.symbol_id, ()):
                if p.name == name:
                    decls.append(Decl("param", level, param=p))
            for c in self.view.children.get(fn.symbol_id, ()):
                if c.name == name and c.type in self.local_symbol_types:
                    decls.append(Decl("symbol", level, symbol=c))
            for v in self.view.variables_by_symbol.get(fn.symbol_id, ()):
                if v.name == name and v.scope in ("LOCAL", None):
                    decls.append(Decl("variable", level, var=v))
            for imp in local_imps.get(fn.qualified_name, {}).get(name, ()):
                decls.append(Decl("import", level, imp=imp))
        top = len(chain)
        fs = self.file(f)
        decls += [Decl("symbol", top, symbol=s) for s in fs.symbols.get(name, ())]
        decls += [Decl("import", top, imp=i) for i in fs.imports.get(name, ())]
        decls += [Decl("variable", top, var=v) for v in fs.variables.get(name, ())]
        return self._decide(self.refine(decls, space))

    def refine(self, decls: list[Decl], space: str) -> list[Decl]:
        """Hook: a language narrows the declarations that count (value vs type space, overload sets). JavaScript: none."""
        return decls

    @staticmethod
    def _decide(decls: list[Decl]) -> Lookup:
        if not decls:
            return Lookup("NONE")
        if len(decls) == 1:
            return Lookup("ONE", decls[0], tuple(decls))
        nearest = min(d.level for d in decls)
        near = [d for d in decls if d.level == nearest]
        if len(near) == 1 and near[0].kind == "param":
            return Lookup("PARAM", near[0], tuple(decls))
        if all(d.kind == "symbol" for d in decls) and len({d.level for d in decls}) == 1:
            return Lookup("CONDITIONAL", None, tuple(decls))
        return Lookup("REBOUND", None, tuple(decls))
