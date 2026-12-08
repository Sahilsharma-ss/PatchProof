"""
Python structural extractor (syntactic facts only).

Design rules:
  * Report only what the AST states. Never guess call targets or types.
  * Anything that needs cross-file knowledge (import targets, call targets,
    inheritance targets) is left for dependency_resolver.py, but we emit all
    the raw facts it needs (relative-import levels, resolved dotted module
    names, candidate modules, receiver text, self/super flags, symbol ids).
  * Never crash on a bad file: return a FileInfo with `parse_error` set.
  * Stateless between files, so one instance is safe to share across threads.
"""

from __future__ import annotations

import ast
import builtins
import hashlib
import io
import re
import tokenize
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator, Optional, Sequence

from app.services.parser.extractors.base_extractor import BaseExtractor
from app.services.parser.models.parser_models import (
    CallInfo,
    FileInfo,
    ImportInfo,
    ParameterInfo,
    SymbolInfo,
    VariableInfo,
)

_FUNC_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)
_SCOPE_NODES = _FUNC_NODES + (ast.ClassDef, ast.Lambda)
_TRY_NODES = tuple(getattr(ast, n) for n in ("Try", "TryStar") if hasattr(ast, n))
_NESTED_NODES = (ast.stmt, ast.ExceptHandler) + (
    (ast.match_case,) if hasattr(ast, "match_case") else ()
)
_MATCH_CASE = getattr(ast, "match_case", None)
_MATCH_BINDERS = tuple(
    getattr(ast, n) for n in ("MatchAs", "MatchStar") if hasattr(ast, n)
)
_TYPE_ALIAS_NODE = getattr(ast, "TypeAlias", None)
_BRANCH_NODES = (
    ast.If, ast.IfExp, ast.For, ast.AsyncFor, ast.While,
    ast.ExceptHandler, ast.Assert,
)

_LINE_SPLIT = re.compile(r"\r\n|\r|\n")
_FINAL_RE = re.compile(r"^(typing(_extensions)?\.)?Final\b")
_TYPE_ALIAS_RE = re.compile(r"(^|\.)TypeAlias$")

# Matched on the last dotted component of a decorator name.
_DECORATOR_TAGS = {
    "staticmethod": "staticmethod",
    "classmethod": "classmethod",
    "abstractmethod": "abstract",
    "property": "property",
    "cached_property": "cached_property",
    "setter": "property_setter",
    "getter": "property_getter",
    "deleter": "property_deleter",
    "overload": "overload",
    "contextmanager": "context_manager",
    "asynccontextmanager": "context_manager",
    "lru_cache": "cached",
    "cache": "cached",
    "dataclass": "dataclass",
    "final": "final",
    "override": "override",
}

# Matched on the last dotted component of a base class (name-based only; the
# resolver can confirm these against real definitions later).
_BASE_TAGS = {
    "Enum": "enum", "IntEnum": "enum", "StrEnum": "enum",
    "Flag": "enum", "IntFlag": "enum",
    "Protocol": "protocol",
    "ABC": "abstract",
    "TypedDict": "typed_dict",
    "NamedTuple": "named_tuple",
}

_IMPLICIT_CLASSMETHODS = {"__init_subclass__", "__class_getitem__"}

# Names that exist without being defined or imported: builtins plus the module dunders.
_BUILTIN_NAMES = frozenset(dir(builtins)) | {
    "__name__", "__file__", "__doc__", "__package__", "__spec__", "__path__",
    "__loader__", "__builtins__", "__debug__", "__annotations__",
}

# One call argument is kept as source text up to this many characters.
_MAX_ARG_LEN = 120

# A syntax error is repaired by blanking the offending line; give up after this many repairs.
_MAX_REPAIRS = 25


@dataclass
class _Ctx:
    """Per-file state. Created fresh for every extraction."""
    rel_path: str
    module_name: Optional[str]
    is_package_init: bool
    lines: list[str]
    seen_ids: dict[str, int] = field(default_factory=dict)
    # Names bound at module level: name -> "IMPORT" | "MODULE" (for free-name classification).
    module_bindings: dict[str, str] = field(default_factory=dict)
    # Modules imported with `from x import *` (their names are unknown).
    star_modules: list[str] = field(default_factory=list)
    # Names bound by the enclosing *functions* (class bodies are not visible to nested code).
    enclosing: list[set] = field(default_factory=list)


@dataclass
class _ScopeScan:
    """Everything found directly inside one scope (nested scopes excluded)."""
    scope: str
    self_name: Optional[str] = None
    attr_scope: str = "INSTANCE"
    owner: Optional[str] = None
    variables: list[VariableInfo] = field(default_factory=list)
    instance_attributes: list[VariableInfo] = field(default_factory=list)
    calls: list[CallInfo] = field(default_factory=list)
    raises: list[str] = field(default_factory=list)
    handled: list[str] = field(default_factory=list)
    globals_declared: list[str] = field(default_factory=list)
    nonlocals_declared: list[str] = field(default_factory=list)
    loads: set[str] = field(default_factory=set)
    stores: set[str] = field(default_factory=set)
    attrs: set[str] = field(default_factory=set)
    complexity: int = 1
    has_yield: bool = False


class PythonExtractor(BaseExtractor):
    """
    Extracts structural information from Python source files using the
    built-in `ast` module.

    Args:
        repo_root: Repository root. Enables module-name computation and
            absolute resolution of relative imports.
        source_roots: Directories under repo_root that are import roots
            (e.g. ("src",)), stripped when computing module names.
        include_source: Store each symbol's source text in `SymbolInfo.source`.
        max_value_length: Truncate stored expression text (values, defaults).
        max_docstring_length: Truncate stored docstrings.
        max_file_bytes: Files larger than this are skipped with parse_error.
        raise_on_error: Raise instead of returning FileInfo(parse_error=...).
    """

    language = "python"
    extensions = (".py", ".pyi")

    def __init__(
        self,
        repo_root: str | Path | None = None,
        source_roots: Sequence[str] = (),
        include_source: bool = False,
        max_value_length: int = 300,
        max_docstring_length: int = 4000,
        max_file_bytes: int = 5_000_000,
        raise_on_error: bool = False,
    ) -> None:
        super().__init__(
            repo_root=repo_root,
            max_file_bytes=max_file_bytes,
            raise_on_error=raise_on_error,
        )
        self.source_roots = tuple(source_roots)
        self.include_source = include_source
        self.max_value_length = max_value_length
        self.max_docstring_length = max_docstring_length

    # ==================================================================
    # PUBLIC API
    # ==================================================================

    def extract(self, file_path: str | Path) -> FileInfo:
        path = Path(file_path)

        try:
            if path.stat().st_size > self.max_file_bytes:
                return self._failure(
                    path, f"file larger than {self.max_file_bytes} bytes"
                )
            data = path.read_bytes()
        except OSError as exc:
            if self.raise_on_error:
                raise
            return self._failure(path, f"{type(exc).__name__}: {exc}")

        source, encoding = self._decode(data)
        return self.extract_source(source, file_path=path, encoding=encoding)

    def extract_source(
        self,
        source: str,
        file_path: str | Path = "<string>",
        encoding: str = "utf-8",
    ) -> FileInfo:
        path = Path(file_path)
        lines = _LINE_SPLIT.split(source)
        if lines and lines[-1] == "":
            lines.pop()

        ctx = self._make_ctx(path, lines)

        file_info = FileInfo(
            file_path=str(path),
            language="python",
            start_line=1,
            end_line=max(1, len(lines)),
            relative_path=ctx.rel_path,
            module_name=ctx.module_name,
            encoding=encoding,
            content_hash=hashlib.sha256(
                source.encode("utf-8", errors="replace")
            ).hexdigest(),
        )

        try:
            tree, recovered = self._parse_tolerant(source, str(path))
        except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
            if self.raise_on_error:
                raise
            file_info.parse_error = f"{type(exc).__name__}: {exc}"
            return file_info
        if recovered:
            # Partial result: the facts below come from the file minus the skipped lines.
            file_info.parse_error = recovered

        file_info.docstring = self._docstring(tree)
        file_info.imports = self._extract_imports(tree.body, ctx)
        module_scan = self._scan_scope(tree.body, "GLOBAL")
        self._collect_module_bindings(tree.body, file_info.imports, module_scan.stores, ctx)

        file_info.global_variables = module_scan.variables
        file_info.module_calls = module_scan.calls
        file_info.exports = self._extract_exports(tree.body)
        file_info.has_main_guard = any(
            isinstance(node, ast.If) and self._is_main_guard(node.test)
            for node in tree.body
        )

        self._extract_symbols(tree.body, file_info.symbols, ctx, None, None)
        return file_info

    # ==================================================================
    # FILE / MODULE HELPERS
    # ==================================================================

    def _parse_tolerant(self, source: str, filename: str) -> tuple[ast.Module, Optional[str]]:
        """
        `ast.parse` that survives a few bad lines (Python 2 `print x`, syntax newer than this
        interpreter, template placeholders). On a SyntaxError the offending line is replaced by
        `pass` (or `if 1:` when it opens a block), keeping every other line number intact, and
        parsing is retried. Returns (tree, None) for a clean file, or (tree, message) when lines
        had to be skipped. Raises the original error if the file cannot be repaired.
        """
        lines = source.split("\n")
        first_exc: Optional[SyntaxError] = None
        skipped: list[int] = []

        for _ in range(_MAX_REPAIRS + 1):
            try:
                tree = ast.parse("\n".join(lines), filename=filename)
            except SyntaxError as exc:
                if first_exc is None:
                    first_exc = exc
                lineno = exc.lineno
                if not lineno or lineno > len(lines) or lineno in skipped:
                    raise first_exc from exc
                text = lines[lineno - 1]
                stripped = text.strip()
                if not stripped:
                    raise first_exc from exc
                indent = text[: len(text) - len(text.lstrip())]
                lines[lineno - 1] = indent + self._neutral_statement(stripped)
                skipped.append(lineno)
                continue
            if not skipped:
                return tree, None
            shown = ", ".join(str(n) for n in sorted(skipped))
            return tree, f"{type(first_exc).__name__}: {first_exc} (recovered; skipped line(s) {shown})"

        raise first_exc or SyntaxError("too many syntax errors")

    @staticmethod
    def _neutral_statement(stripped: str) -> str:
        """A valid stand-in for a line that did not parse, keeping any surrounding block intact."""
        if stripped.startswith("except"):
            return "except Exception:"          # stays a handler of the enclosing `try`
        if stripped.startswith("elif"):
            return "elif 1:"
        if stripped.startswith("else"):
            return "else:"
        if stripped.startswith("finally"):
            return "finally:"
        return "if 1:" if stripped.endswith(":") else "pass"

    def _collect_module_bindings(
        self, body: Sequence[ast.AST], imports: list, stores: set, ctx: "_Ctx"
    ) -> None:
        """Which names the module itself defines or imports (used to classify free names)."""
        for imp in imports:
            if imp.is_star:
                ctx.star_modules.append(imp.resolved_module or imp.module)
            elif imp.imported_names:
                for n in imp.imported_names:
                    ctx.module_bindings[imp.name_aliases.get(n, n)] = "IMPORT"
            else:
                ctx.module_bindings[imp.alias or imp.module.split(".")[0]] = "IMPORT"

        def visit(nodes: Sequence[ast.AST]) -> None:
            for n in nodes:
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    ctx.module_bindings.setdefault(n.name, "MODULE")
                elif isinstance(n, (ast.If, ast.Try, ast.With, ast.For, ast.While)):
                    for field_name in ("body", "orelse", "finalbody", "handlers"):
                        for sub in getattr(n, field_name, []) or []:
                            visit(sub.body if isinstance(sub, ast.ExceptHandler) else [sub])
        visit(body)
        for name in stores:          # plain assignments at module level (also inside if/try)
            ctx.module_bindings.setdefault(name, "MODULE")

    def _classify_free_names(
        self, free_names: list[str], ctx: "_Ctx"
    ) -> tuple[dict[str, str], dict[str, list[str]]]:
        """
        free name -> CAPTURED | IMPORT | MODULE | BUILTIN | WILDCARD | UNRESOLVED, following
        Python's lookup order (enclosing function, module, builtins). WILDCARD means the name
        may come from a `from x import *`; the candidate modules are returned alongside.
        """
        kinds: dict[str, str] = {}
        candidates: dict[str, list[str]] = {}
        for name in free_names:
            if any(name in scope for scope in ctx.enclosing):
                kinds[name] = "CAPTURED"
            elif name in ctx.module_bindings:
                kinds[name] = ctx.module_bindings[name]
            elif name in _BUILTIN_NAMES:
                kinds[name] = "BUILTIN"
            elif ctx.star_modules:
                kinds[name] = "WILDCARD"
                candidates[name] = list(ctx.star_modules)
            else:
                kinds[name] = "UNRESOLVED"
        return kinds, candidates

    @staticmethod
    def _type_params(node: ast.AST) -> list[str]:
        """PEP 695 type parameters, e.g. `def f[T: int, *Ts, **P]` -> ["T: int", "*Ts", "**P"]."""
        out: list[str] = []
        for tp in getattr(node, "type_params", None) or []:
            kind = type(tp).__name__
            text = {"TypeVarTuple": "*", "ParamSpec": "**"}.get(kind, "") + tp.name
            bound = getattr(tp, "bound", None)
            if bound is not None:
                text += f": {ast.unparse(bound)}"
            default = getattr(tp, "default_value", None)
            if default is not None:
                text += f" = {ast.unparse(default)}"
            out.append(text)
        return out

    def _failure(self, path: Path, message: str) -> FileInfo:
        return FileInfo(
            file_path=str(path),
            language="python",
            relative_path=path.as_posix(),
            parse_error=message,
        )

    @staticmethod
    def _decode(data: bytes) -> tuple[str, str]:
        try:
            encoding, _ = tokenize.detect_encoding(io.BytesIO(data).readline)
        except (SyntaxError, LookupError):
            encoding = "utf-8"
        try:
            return data.decode(encoding), encoding
        except (UnicodeDecodeError, LookupError):
            return data.decode("utf-8", errors="replace"), "utf-8 (lossy)"

    def _make_ctx(self, path: Path, lines: list[str]) -> _Ctx:
        rel_path = path.as_posix()
        module_name: Optional[str] = None
        is_init = path.name == "__init__.py"

        if self.repo_root is not None:
            try:
                rel = path.resolve().relative_to(self.repo_root)
                rel_path = rel.as_posix()
                parts = list(rel.with_suffix("").parts)
                if parts and parts[0] in self.source_roots:
                    parts = parts[1:]
                if parts and parts[-1] == "__init__":
                    parts = parts[:-1]
                module_name = ".".join(parts) or None
            except (ValueError, OSError):
                pass

        return _Ctx(
            rel_path=rel_path,
            module_name=module_name,
            is_package_init=is_init,
            lines=lines,
        )

    def _docstring(self, node: ast.AST) -> Optional[str]:
        try:
            doc = ast.get_docstring(node, clean=True)  # type: ignore[arg-type]
        except TypeError:
            return None
        if doc and self.max_docstring_length and len(doc) > self.max_docstring_length:
            doc = doc[: self.max_docstring_length] + "…"
        return doc

    # ==================================================================
    # SCOPE WALKING
    # ==================================================================

    @staticmethod
    def _definition_time_nodes(node: ast.AST) -> Iterator[ast.AST]:
        """Parts of a def/class/lambda evaluated in the *enclosing* scope."""
        if isinstance(node, _FUNC_NODES):
            yield from node.decorator_list
            yield from node.args.defaults
            yield from (d for d in node.args.kw_defaults if d is not None)
        elif isinstance(node, ast.ClassDef):
            yield from node.decorator_list
            yield from node.bases
            yield from (kw.value for kw in node.keywords)
        elif isinstance(node, ast.Lambda):
            yield from node.args.defaults
            yield from (d for d in node.args.kw_defaults if d is not None)

    def _walk_scope(self, nodes: Sequence[ast.AST]) -> Iterator[ast.AST]:
        """
        Pre-order walk of one scope. Nested def/class/lambda nodes are yielded
        but their bodies are not entered; their decorators, defaults and base
        classes (evaluated in this scope) are.
        """
        stack = list(reversed(list(nodes)))
        while stack:
            node = stack.pop()
            yield node
            if isinstance(node, _SCOPE_NODES):
                children = list(self._definition_time_nodes(node))
            else:
                children = list(ast.iter_child_nodes(node))
            stack.extend(reversed(children))

    # ==================================================================
    # IMPORTS
    # ==================================================================

    def _extract_imports(
        self, body: Sequence[ast.AST], ctx: _Ctx
    ) -> list[ImportInfo]:
        imports: list[ImportInfo] = []
        self._collect_imports(body, imports, ctx, "MODULE", False, False)
        imports.sort(key=lambda item: item.start_line)
        return imports

    def _collect_imports(
        self,
        nodes: Sequence[ast.AST],
        out: list[ImportInfo],
        ctx: _Ctx,
        scope: str,
        conditional: bool,
        type_checking: bool,
    ) -> None:
        for node in nodes:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    out.append(
                        ImportInfo(
                            module=alias.name,
                            alias=alias.asname,
                            resolved_module=alias.name,
                            candidate_modules=[alias.name],
                            scope=scope,
                            is_conditional=conditional,
                            is_type_checking=type_checking,
                            start_line=node.lineno,
                            end_line=node.end_lineno or node.lineno,
                        )
                    )
                continue

            if isinstance(node, ast.ImportFrom):
                out.append(self._import_from(node, ctx, scope, conditional, type_checking))
                continue

            child_scope = scope
            if isinstance(node, _FUNC_NODES + (ast.ClassDef,)):
                child_scope = node.name if scope == "MODULE" else f"{scope}.{node.name}"

            if isinstance(node, ast.If):
                is_tc = self._is_type_checking(node.test)
                self._collect_imports(
                    node.body, out, ctx, child_scope, True, type_checking or is_tc
                )
                self._collect_imports(
                    node.orelse, out, ctx, child_scope, True, type_checking
                )
                continue

            child_conditional = conditional or isinstance(node, _TRY_NODES)
            children = [
                c for c in ast.iter_child_nodes(node) if isinstance(c, _NESTED_NODES)
            ]
            if children:
                self._collect_imports(
                    children, out, ctx, child_scope, child_conditional, type_checking
                )

    def _import_from(
        self,
        node: ast.ImportFrom,
        ctx: _Ctx,
        scope: str,
        conditional: bool,
        type_checking: bool,
    ) -> ImportInfo:
        module = node.module or ""
        level = node.level or 0
        resolved = self._resolve_module(module, level, ctx)
        names = [a.name for a in node.names]
        is_star = "*" in names

        candidates: list[str] = []
        if resolved:
            candidates.append(resolved)
            if not is_star:
                candidates.extend(f"{resolved}.{n}" for n in names)
        elif level and not module and not is_star and ctx.module_name:
            pass  # beyond top-level package; leave unresolved

        return ImportInfo(
            module=module,
            alias=None,
            imported_names=names,
            name_aliases={a.name: a.asname for a in node.names if a.asname},
            level=level,
            is_relative=level > 0,
            is_star=is_star,
            resolved_module=resolved,
            candidate_modules=candidates,
            scope=scope,
            is_conditional=conditional,
            is_type_checking=type_checking,
            start_line=node.lineno,
            end_line=node.end_lineno or node.lineno,
        )

    @staticmethod
    def _resolve_module(module: str, level: int, ctx: _Ctx) -> Optional[str]:
        if level == 0:
            return module or None
        if not ctx.module_name:
            return None
        package = ctx.module_name.split(".")
        if not ctx.is_package_init:
            package = package[:-1]
        up = level - 1
        if up > len(package):
            return None
        base = package[: len(package) - up]
        parts = base + ([module] if module else [])
        return ".".join(parts) or None

    @staticmethod
    def _is_type_checking(test: ast.AST) -> bool:
        return (
            (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING")
            or (isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING")
        )

    @staticmethod
    def _is_main_guard(test: ast.AST) -> bool:
        if not (
            isinstance(test, ast.Compare)
            and len(test.ops) == 1
            and isinstance(test.ops[0], ast.Eq)
        ):
            return False
        sides = [test.left, test.comparators[0]]
        has_name = any(isinstance(s, ast.Name) and s.id == "__name__" for s in sides)
        has_main = any(
            isinstance(s, ast.Constant) and s.value == "__main__" for s in sides
        )
        return has_name and has_main

    def _extract_exports(self, body: Sequence[ast.AST]) -> list[str]:
        exports: list[str] = []
        for node in self._walk_scope(body):
            value = None
            if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets
            ):
                value = node.value
            elif (
                isinstance(node, (ast.AnnAssign, ast.AugAssign))
                and isinstance(node.target, ast.Name)
                and node.target.id == "__all__"
            ):
                value = node.value
            if isinstance(value, (ast.List, ast.Tuple)):
                exports.extend(
                    e.value
                    for e in value.elts
                    if isinstance(e, ast.Constant) and isinstance(e.value, str)
                )
        return exports

    # ==================================================================
    # SYMBOLS
    # ==================================================================

    def _extract_symbols(
        self,
        nodes: Sequence[ast.AST],
        out: list[SymbolInfo],
        ctx: _Ctx,
        parent_name: Optional[str],
        parent_type: Optional[str],
    ) -> None:
        for node in self._walk_scope(nodes):
            if isinstance(node, ast.ClassDef):
                out.append(self._build_class(node, ctx, parent_name))
            elif isinstance(node, _FUNC_NODES):
                out.append(self._build_function(node, ctx, parent_name, parent_type))

    def _claim_id(self, ctx: _Ctx, qualified: str) -> tuple[str, int]:
        index = ctx.seen_ids.get(qualified, 0)
        ctx.seen_ids[qualified] = index + 1
        base = f"{ctx.rel_path}::{qualified}"
        return (base if index == 0 else f"{base}#{index}"), index

    def _body_info(
        self, ctx: _Ctx, start: int, end: int
    ) -> tuple[str, Optional[str]]:
        text = "\n".join(ctx.lines[start - 1 : end])
        digest = hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()
        return digest, (text if self.include_source else None)

    # ---------------------------------------------------------------- class

    def _build_class(
        self, node: ast.ClassDef, ctx: _Ctx, parent_name: Optional[str]
    ) -> SymbolInfo:
        qualified = f"{parent_name}.{node.name}" if parent_name else node.name
        symbol_id, def_index = self._claim_id(ctx, qualified)

        bases = [self._src(b, 0) or "" for b in node.bases]
        keywords = {
            (kw.arg or "**"): self._src(kw.value, 0) or "" for kw in node.keywords
        }
        dec_names = [self._decorator_name(d) for d in node.decorator_list]
        tags = self._dedupe(self._decorator_tags(dec_names))
        for base in node.bases:
            tag = _BASE_TAGS.get((self._dotted(base) or "").rsplit(".", 1)[-1])
            if tag:
                tags.append(tag)
        if "ABCMeta" in (keywords.get("metaclass") or ""):
            tags.append("abstract")
        if node.name.startswith("_"):
            tags.append("protected" if not node.name.startswith("__") else "private")

        scan = self._scan_scope(node.body, "CLASS", owner=qualified)

        start = min([node.lineno] + [d.lineno for d in node.decorator_list])
        end = node.end_lineno or node.lineno
        body_hash, source = self._body_info(ctx, start, end)

        header_args = bases + [f"{k}={v}" for k, v in keywords.items()]
        symbol = SymbolInfo(
            name=node.name,
            symbol_type="CLASS",
            start_line=node.lineno,
            end_line=end,
            qualified_name=qualified,
            parent_name=parent_name,
            decorators=[self._src(d, 0) or "" for d in node.decorator_list],
            base_classes=bases,
            variables=scan.variables,
            calls=scan.calls,
            symbol_id=symbol_id,
            definition_index=def_index,
            decorated_start_line=start,
            signature=f"class {node.name}({', '.join(header_args)})"
            if header_args else f"class {node.name}",
            docstring=self._docstring(node),
            body_hash=body_hash,
            source=source,
            class_keywords=keywords,
            complexity=scan.complexity,
            visibility=self._visibility(node.name),
            type_parameters=self._type_params(node),
        )

        self._extract_symbols(node.body, symbol.children, ctx, qualified, "CLASS")

        for child in symbol.children:
            if child.symbol_type == "METHOD":
                symbol.instance_attributes.extend(child.instance_attributes)
                if "abstract" in child.tags and "abstract" not in tags:
                    tags.append("abstract")
        symbol.tags = self._dedupe(tags)
        return symbol

    # ------------------------------------------------------------- function

    def _build_function(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        ctx: _Ctx,
        parent_name: Optional[str],
        parent_type: Optional[str],
    ) -> SymbolInfo:
        qualified = f"{parent_name}.{node.name}" if parent_name else node.name
        symbol_id, def_index = self._claim_id(ctx, qualified)

        parameters = self._extract_parameters(node.args)
        dec_names = [self._decorator_name(d) for d in node.decorator_list]
        is_method = parent_type == "CLASS"
        tags = self._function_tags(node, dec_names, parent_type)

        self_name: Optional[str] = None
        if (
            is_method
            and "staticmethod" not in tags
            and parameters
            and parameters[0].kind in ("POSITIONAL_ONLY", "POSITIONAL_OR_KEYWORD")
        ):
            self_name = parameters[0].name
        attr_scope = "CLASS" if "classmethod" in tags else "INSTANCE"

        scan = self._scan_scope(node.body, "LOCAL", self_name, attr_scope, qualified)

        bound = {p.name for p in parameters} | scan.stores
        bound -= set(scan.globals_declared) | set(scan.nonlocals_declared)
        free_names = sorted(scan.loads - bound)
        free_kinds, free_candidates = self._classify_free_names(free_names, ctx)
        if "generator" not in tags and scan.has_yield:
            tags.append("generator")

        start = min([node.lineno] + [d.lineno for d in node.decorator_list])
        end = node.end_lineno or node.lineno
        body_hash, source = self._body_info(ctx, start, end)

        returns = self._src(node.returns, 0)
        prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
        signature = f"{prefix} {node.name}({self._src(node.args, 0) or ''})"
        if returns:
            signature += f" -> {returns}"

        symbol = SymbolInfo(
            name=node.name,
            symbol_type="METHOD" if is_method else "FUNCTION",
            start_line=node.lineno,
            end_line=end,
            qualified_name=qualified,
            parent_name=parent_name,
            parameters=parameters,
            return_type=returns,
            decorators=[self._src(d, 0) or "" for d in node.decorator_list],
            variables=scan.variables,
            calls=scan.calls,
            symbol_id=symbol_id,
            definition_index=def_index,
            decorated_start_line=start,
            signature=signature,
            docstring=self._docstring(node),
            body_hash=body_hash,
            source=source,
            tags=self._dedupe(tags),
            complexity=scan.complexity,
            visibility=self._visibility(node.name),
            raises=self._dedupe(self._effective_raises(scan)),
            handled_exceptions=self._dedupe(scan.handled),
            global_declarations=self._dedupe(scan.globals_declared),
            nonlocal_declarations=self._dedupe(scan.nonlocals_declared),
            instance_attributes=scan.instance_attributes,
            accessed_attributes=sorted(scan.attrs),
            free_names=free_names,
            free_name_kinds=free_kinds,
            free_name_candidates=free_candidates,
            type_parameters=self._type_params(node),
        )

        ctx.enclosing.append(bound | set(scan.globals_declared) - set(scan.nonlocals_declared))
        try:
            self._extract_symbols(node.body, symbol.children, ctx, qualified, "FUNCTION")
        finally:
            ctx.enclosing.pop()
        return symbol

    @staticmethod
    def _effective_raises(scan: "_ScopeScan") -> list[str]:
        """A bare `raise` re-raises what the enclosing `except` caught; name those types."""
        out = [r for r in scan.raises if r != "<re-raise>"]
        if "<re-raise>" in scan.raises:
            out += [h for h in scan.handled if h != "<bare>"]
        return out

    def _function_tags(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        dec_names: list[str],
        parent_type: Optional[str],
    ) -> list[str]:
        tags: list[str] = []
        if isinstance(node, ast.AsyncFunctionDef):
            tags.append("async")
        tags.extend(self._decorator_tags(dec_names))
        if "staticmethod" in tags:
            tags.append("static")

        if parent_type == "CLASS" and node.name in _IMPLICIT_CLASSMETHODS:
            tags.append("classmethod")
        if node.name == "__init__":
            tags.append("constructor")
        if node.name.startswith("__") and node.name.endswith("__"):
            tags.append("dunder")
        elif node.name.startswith("__"):
            tags.append("private")
        elif node.name.startswith("_"):
            tags.append("protected")
        if parent_type == "FUNCTION":
            tags.append("nested")
        return self._dedupe(tags)

    @staticmethod
    def _visibility(name: str) -> str:
        """Python has no access keywords; this follows the naming convention.
        __x (not dunder) is name-mangled -> private; _x -> protected."""
        if name.startswith("__") and name.endswith("__"):
            return "public"
        if name.startswith("__"):
            return "private"
        if name.startswith("_"):
            return "protected"
        return "public"

    def _decorator_tags(self, names: Sequence[str]) -> list[str]:
        tags = []
        for name in names:
            tag = _DECORATOR_TAGS.get(name.rsplit(".", 1)[-1])
            if tag:
                tags.append(tag)
        return tags

    def _decorator_name(self, node: ast.AST) -> str:
        target = node.func if isinstance(node, ast.Call) else node
        return self._dotted(target) or ""

    # ------------------------------------------------------------ parameters

    def _extract_parameters(self, args: ast.arguments) -> list[ParameterInfo]:
        params: list[ParameterInfo] = []

        positional = list(args.posonlyargs) + list(args.args)
        defaults: list[Optional[ast.AST]] = (
            [None] * (len(positional) - len(args.defaults)) + list(args.defaults)
        )
        for index, (arg, default) in enumerate(zip(positional, defaults)):
            params.append(
                ParameterInfo(
                    name=arg.arg,
                    type_hint=self._src(arg.annotation, 0),
                    default_value=self._src(default),
                    kind="POSITIONAL_ONLY"
                    if index < len(args.posonlyargs)
                    else "POSITIONAL_OR_KEYWORD",
                )
            )

        if args.vararg:
            params.append(
                ParameterInfo(
                    name=args.vararg.arg,
                    type_hint=self._src(args.vararg.annotation, 0),
                    kind="VAR_POSITIONAL",
                )
            )

        for arg, default in zip(args.kwonlyargs, args.kw_defaults):
            params.append(
                ParameterInfo(
                    name=arg.arg,
                    type_hint=self._src(arg.annotation, 0),
                    default_value=self._src(default),
                    kind="KEYWORD_ONLY",
                )
            )

        if args.kwarg:
            params.append(
                ParameterInfo(
                    name=args.kwarg.arg,
                    type_hint=self._src(args.kwarg.annotation, 0),
                    kind="VAR_KEYWORD",
                )
            )
        return params

    # ==================================================================
    # SCOPE SCAN (calls, variables, raises, handlers, names, complexity)
    # ==================================================================

    def _scan_scope(
        self,
        body: Sequence[ast.AST],
        scope: str,
        self_name: Optional[str] = None,
        attr_scope: str = "INSTANCE",
        owner: Optional[str] = None,
    ) -> _ScopeScan:
        scan = _ScopeScan(
            scope=scope, self_name=self_name, attr_scope=attr_scope, owner=owner
        )
        awaited: set[int] = set()
        comps = self._comprehension_spans(body)

        for node in self._walk_scope(body):

            # ---- complexity ------------------------------------------------
            if isinstance(node, _BRANCH_NODES):
                scan.complexity += 1
            elif isinstance(node, ast.BoolOp):
                scan.complexity += max(0, len(node.values) - 1)
            elif isinstance(node, ast.comprehension):
                scan.complexity += 1 + len(node.ifs)
            elif _MATCH_CASE is not None and isinstance(node, _MATCH_CASE):
                scan.complexity += 1

            # ---- statements / expressions ---------------------------------
            if isinstance(node, ast.Call):
                info = self._call_info(node, id(node) in awaited, self_name)
                info.comprehension_vars = self._comprehension_vars_at(comps, node)
                scan.calls.append(info)

            elif isinstance(node, ast.Await):
                if isinstance(node.value, ast.Call):
                    awaited.add(id(node.value))

            elif isinstance(node, ast.Lambda):
                self._lambda_calls(node, scan, self_name)

            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    self._bind(scan, target, node.value, node, "ASSIGN")

            elif isinstance(node, ast.AnnAssign):
                hint = self._src(node.annotation, 0)
                kind = "TYPE_ALIAS" if hint and _TYPE_ALIAS_RE.search(hint) else "ANNOTATED"
                self._bind(scan, node.target, node.value, node, kind, hint)

            elif isinstance(node, ast.AugAssign):
                self._bind(scan, node.target, node.value, node, "AUGMENTED")

            elif isinstance(node, ast.NamedExpr):
                self._bind(scan, node.target, node.value, node, "WALRUS")

            elif isinstance(node, (ast.For, ast.AsyncFor)):
                self._bind(scan, node.target, node.iter, node, "LOOP")

            elif isinstance(node, (ast.With, ast.AsyncWith)):
                for item in node.items:
                    if item.optional_vars is not None:
                        self._bind(
                            scan, item.optional_vars, item.context_expr, node, "WITH"
                        )

            elif isinstance(node, ast.ExceptHandler):
                scan.handled.extend(self._exception_names(node.type))
                if node.name:
                    scan.stores.add(node.name)
                    scan.variables.append(
                        self._variable(
                            scan, node.name, None, node, "EXCEPT",
                            self._src(node.type, 0), scan.scope,
                        )
                    )

            elif _TYPE_ALIAS_NODE is not None and isinstance(node, _TYPE_ALIAS_NODE):
                if isinstance(node.name, ast.Name):
                    scan.variables.append(
                        self._variable(
                            scan, node.name.id, node.value, node,
                            "TYPE_ALIAS", None, scan.scope,
                        )
                    )

            elif isinstance(node, ast.Global):
                scan.globals_declared.extend(node.names)

            elif isinstance(node, ast.Nonlocal):
                scan.nonlocals_declared.extend(node.names)

            elif isinstance(node, ast.Raise):
                scan.raises.append(self._raise_name(node))

            elif isinstance(node, (ast.Yield, ast.YieldFrom)):
                scan.has_yield = True

            elif isinstance(node, ast.Import):
                for alias in node.names:
                    scan.stores.add(alias.asname or alias.name.split(".")[0])

            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    scan.stores.add(alias.asname or alias.name)

            elif isinstance(node, _SCOPE_NODES[:3]):  # def / async def / class
                scan.stores.add(node.name)

            elif _MATCH_BINDERS and isinstance(node, _MATCH_BINDERS):
                if getattr(node, "name", None):
                    scan.stores.add(node.name)
                    scan.variables.append(
                        self._variable(scan, node.name, None, node, "MATCH", None, scan.scope))

            elif isinstance(node, ast.Name):
                if isinstance(node.ctx, ast.Load):
                    scan.loads.add(node.id)
                else:
                    scan.stores.add(node.id)

            elif isinstance(node, ast.Attribute):
                if (
                    self_name
                    and isinstance(node.value, ast.Name)
                    and node.value.id == self_name
                ):
                    scan.attrs.add(node.attr)

        scan.calls.sort(key=lambda c: (c.start_line, c.column))
        return scan

    # ------------------------------------------------------------------ calls

    _COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)

    def _comprehension_spans(self, nodes: Sequence[ast.AST]) -> list[tuple[tuple, tuple, list[str]]]:
        """(start, end, loop-variable names) of every comprehension directly in this scope."""
        spans = []
        for n in self._walk_scope(nodes):
            if isinstance(n, self._COMPREHENSIONS):
                names = sorted({t.id for g in n.generators for t in ast.walk(g.target)
                                if isinstance(t, ast.Name)})
                spans.append(((n.lineno, n.col_offset), (n.end_lineno or n.lineno, n.end_col_offset or 0), names))
        return spans

    @staticmethod
    def _comprehension_vars_at(spans, call: ast.AST) -> list[str]:
        """Loop variables of the comprehensions that enclose this call (they shadow outer names inside it)."""
        start = (call.lineno, call.col_offset)                              # type: ignore[attr-defined]
        end = (getattr(call, "end_lineno", None) or call.lineno, getattr(call, "end_col_offset", None) or 0)  # type: ignore[attr-defined]
        out: set[str] = set()
        for s, e, names in spans:
            if s <= start and end <= e:
                out.update(names)
        return sorted(out)

    def _lambda_calls(self, node: ast.Lambda, scan: _ScopeScan, self_name: Optional[str],
                      outer_params: Sequence[str] = ()) -> None:
        """
        Calls in a lambda body. A lambda is not a symbol, so they belong to the enclosing scope, flagged
        `in_lambda`, together with the lambda's own parameter names (which shadow outer names inside the body).
        (Its defaults are evaluated in the enclosing scope and are walked by the caller.)
        """
        a = node.args
        params = sorted({*outer_params, *(x.arg for x in (*a.posonlyargs, *a.args, *a.kwonlyargs))}
                        | {x.arg for x in (a.vararg, a.kwarg) if x is not None})
        comps = self._comprehension_spans([node.body])
        for sub in self._walk_scope([node.body]):
            if isinstance(sub, ast.Call):
                info = self._call_info(sub, False, self_name)
                info.in_lambda = True
                info.lambda_params = params
                info.comprehension_vars = self._comprehension_vars_at(comps, sub)
                scan.calls.append(info)
            elif isinstance(sub, ast.Lambda):
                self._lambda_calls(sub, scan, self_name, params)

    def _call_info(
        self, node: ast.Call, is_await: bool, self_name: Optional[str]
    ) -> CallInfo:
        func = node.func
        called_name: Optional[str] = None
        receiver: Optional[str] = None
        kind = "DYNAMIC"
        is_self = False
        is_super = False

        if isinstance(func, ast.Name):
            called_name, kind = func.id, "NAME"
        elif isinstance(func, ast.Attribute):
            called_name, kind = func.attr, "ATTRIBUTE"
            receiver = self._src(func.value, 0)
            value = func.value
            is_self = (
                bool(self_name)
                and isinstance(value, ast.Name)
                and value.id == self_name
            )
            is_super = (
                isinstance(value, ast.Call)
                and isinstance(value.func, ast.Name)
                and value.func.id == "super"
            )

        return CallInfo(
            called_name=called_name,
            receiver=receiver,
            start_line=node.lineno,
            end_line=node.end_lineno or node.lineno,
            column=node.col_offset,
            callee_expr=self._src(func, 0) or "",
            call_kind=kind,
            arg_count=len(node.args),
            arguments=self._argument_texts(node),
            keyword_names=[kw.arg if kw.arg else "**" for kw in node.keywords],
            is_await=is_await,
            is_self_call=is_self,
            is_super_call=is_super,
        )

    def _argument_texts(self, node: ast.Call) -> list[str]:
        """Source text of each argument: positionals first, then `name=value` / `**mapping`."""
        def clip(text: Optional[str]) -> str:
            text = " ".join((text or "").split())
            return text if len(text) <= _MAX_ARG_LEN else text[: _MAX_ARG_LEN - 1] + "…"

        out = [clip(self._src(a, 0)) for a in node.args]
        for kw in node.keywords:
            out.append(clip(f"{kw.arg}={self._src(kw.value, 0)}") if kw.arg
                       else clip(f"**{self._src(kw.value, 0)}"))
        return out

    # -------------------------------------------------------------- variables

    def _bind(
        self,
        scan: _ScopeScan,
        target: ast.AST,
        value: Optional[ast.AST],
        stmt: ast.AST,
        kind: str,
        type_hint: Optional[str] = None,
    ) -> None:
        if isinstance(target, ast.Name):
            is_global = target.id in scan.globals_declared
            if is_global or target.id in scan.nonlocals_declared:
                # Writes an OUTER variable; it does not create a local one. Recorded as a write so a
                # resolver can see that the outer name is rebound here.
                scan.variables.append(self._variable(
                    scan, target.id, value, stmt,
                    "GLOBAL_WRITE" if is_global else "NONLOCAL_WRITE", type_hint,
                    "GLOBAL" if is_global else "LOCAL"))
                return
            scan.variables.append(
                self._variable(scan, target.id, value, stmt, kind, type_hint, scan.scope)
            )

        elif isinstance(target, (ast.Tuple, ast.List)):
            elts = list(target.elts)
            paired = (
                isinstance(value, (ast.Tuple, ast.List))
                and len(value.elts) == len(elts)
                and not any(isinstance(e, ast.Starred) for e in elts + list(value.elts))
            )
            for index, elt in enumerate(elts):
                self._bind(
                    scan,
                    elt,
                    value.elts[index] if paired else None,  # type: ignore[union-attr]
                    stmt,
                    kind if paired else "UNPACK",
                )

        elif isinstance(target, ast.Starred):
            self._bind(scan, target.value, None, stmt, "UNPACK")

        elif isinstance(target, ast.Attribute):
            if (
                scan.self_name
                and isinstance(target.value, ast.Name)
                and target.value.id == scan.self_name
            ):
                scan.instance_attributes.append(
                    self._variable(
                        scan, target.attr, value, stmt, kind, type_hint, scan.attr_scope
                    )
                )

    def _variable(
        self,
        scan: _ScopeScan,
        name: str,
        value: Optional[ast.AST],
        stmt: ast.AST,
        kind: str,
        type_hint: Optional[str],
        scope: str,
    ) -> VariableInfo:
        return VariableInfo(
            name=name,
            value=self._src(value),
            type_hint=type_hint,
            scope=scope,
            start_line=stmt.lineno,  # type: ignore[attr-defined]
            end_line=getattr(stmt, "end_lineno", None) or stmt.lineno,  # type: ignore[attr-defined]
            kind=kind,
            is_constant=name.isupper(),
            is_final=bool(type_hint and _FINAL_RE.match(type_hint)),
            defined_in=scan.owner,
            value_callee=self._dotted(value.func) if isinstance(value, ast.Call) else None,
        )

    # ------------------------------------------------------- raise / except

    def _raise_name(self, node: ast.Raise) -> str:
        if node.exc is None:
            return "<re-raise>"
        exc = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
        return self._dotted(exc) or self._src(exc, 0) or "<unknown>"

    def _exception_names(self, node: Optional[ast.AST]) -> list[str]:
        if node is None:
            return ["<bare>"]
        elements = node.elts if isinstance(node, ast.Tuple) else [node]
        return [self._dotted(e) or self._src(e, 0) or "<unknown>" for e in elements]

    # ==================================================================
    # GENERIC HELPERS
    # ==================================================================

    def _src(self, node: Optional[ast.AST], limit: Optional[int] = None) -> Optional[str]:
        """Source text of a node. limit=None -> default cap, limit=0 -> no cap."""
        if node is None:
            return None
        try:
            text = ast.unparse(node)
        except (RecursionError, ValueError, AttributeError, TypeError):
            return None
        cap = self.max_value_length if limit is None else limit
        if cap and len(text) > cap:
            text = text[:cap] + "…"
        return text

    def _dotted(self, node: ast.AST) -> Optional[str]:
        """'a.b.c' for pure Name/Attribute chains, else None."""
        parts: list[str] = []
        while isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        if isinstance(node, ast.Name):
            parts.append(node.id)
            return ".".join(reversed(parts))
        return None

    @staticmethod
    def _dedupe(items: Sequence[str]) -> list[str]:
        seen: set[str] = set()
        result: list[str] = []
        for item in items:
            if item not in seen:
                seen.add(item)
                result.append(item)
        return result