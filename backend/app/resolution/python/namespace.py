"""
The module-level namespace of one file: which names it binds, and how (definition, variable, import).
Used for `from m import n` and, later, for `m.n()` calls. Pure: built from the LayerView only.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from ..layer import FileFacts, ImportFacts, LayerView, SymbolFacts, VariableFacts
from .facts import bound_name

DEFINITION_TYPES = ("CLASS", "FUNCTION")


@dataclass
class ModuleNamespace:
    file: FileFacts
    defs: dict[str, list[SymbolFacts]] = field(default_factory=lambda: defaultdict(list))
    variables: dict[str, list[VariableFacts]] = field(default_factory=lambda: defaultdict(list))
    imports: dict[str, list[ImportFacts]] = field(default_factory=lambda: defaultdict(list))
    stars: list[ImportFacts] = field(default_factory=list)      # module-scope `from x import *`, in line order
    exports: tuple[str, ...] | None = None

    def bindings(self, name: str) -> list[tuple[str, object]]:
        """Every module-level binding of `name`, as ('def'|'var'|'import', fact), in a stable order."""
        out: list[tuple[str, object]] = []
        out += [("def", s) for s in sorted(self.defs.get(name, ()), key=lambda s: s.start_line)]
        out += [("var", v) for v in sorted(self.variables.get(name, ()), key=lambda v: (v.line or 0, v.kind or ""))]
        out += [("import", i) for i in sorted(self.imports.get(name, ()), key=lambda i: i.line or 0)]
        return out

    def bound_names(self) -> set[str]:
        return {*self.defs, *self.variables, *self.imports}


def build_namespace(view: LayerView, file: FileFacts) -> ModuleNamespace:
    ns = ModuleNamespace(file, exports=file.exports)
    for s in view.symbols_by_file.get(file.file_id, ()):
        if s.parent_id is None and s.type in DEFINITION_TYPES:
            ns.defs[s.name].append(s)
    for v in view.variables_by_file.get(file.file_id, ()):
        # module-level variables, and writes to a module name from inside a function (`global x; x = ...`)
        if v.scope == "GLOBAL":
            ns.variables[v.name].append(v)
    for i in view.imports_by_file.get(file.file_id, ()):
        if i.scope != "MODULE" or i.is_type_checking:     # function-local or annotation-only: not a module attribute
            continue
        if i.is_star:
            ns.stars.append(i)
        elif bound_name(i):
            ns.imports[bound_name(i)].append(i)
    return ns
