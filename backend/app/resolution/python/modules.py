"""
Module index of one layer: which file provides which dotted module name, derived from file PATHS only
(the extractor's `module_name` depends on an unconfigured `source_roots` and is not trusted; doc 08 section 1.3).

Import roots. A file's *base* is the first ancestor directory without `__init__.py` (the directory its
top-level package lives in). The roots of a layer are the repository root, every file's base and any
configured root (`extra_roots`; reading pyproject/setup.cfg is not done in R2). A module name is computed
relative to every root that contains the file, so one file can have several names and one name several files;
the lookup decides (resolver) and never guesses.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Optional

from ..layer import FileFacts, LayerView

_SUFFIXES = (".py", ".pyi")
_INIT = "__init__"


@dataclass(frozen=True)
class ModuleEntry:
    file_id: uuid.UUID
    path: str
    root: str            # "" = repository root
    name: str            # dotted name relative to `root`
    is_package: bool     # the file is an __init__
    is_stub: bool        # .pyi


def _split_ext(filename: str) -> tuple[str, str]:
    for ext in _SUFFIXES:
        if filename.endswith(ext):
            return filename[: -len(ext)], ext
    return filename, ""


def _dirname(path: str) -> str:
    return path.rsplit("/", 1)[0] if "/" in path else ""


class ModuleIndex:
    def __init__(self, view: LayerView):
        files = sorted(view.files.values(), key=lambda f: f.path)
        self._files = files
        init_dirs = {_dirname(f.path) for f in files
                     if _split_ext(f.path.rsplit("/", 1)[-1])[0] == _INIT}
        self._init_dirs = init_dirs
        self._base: dict[str, str] = {f.path: self._compute_base(f.path) for f in files}
        roots = {""} | set(self._base.values()) | set(view.extra_roots)
        self.roots: tuple[str, ...] = tuple(sorted(roots))

        # root -> name -> entry   (a package beats a module of the same name, a .py beats a .pyi)
        self.names_by_root: dict[str, dict[str, ModuleEntry]] = {r: {} for r in self.roots}
        # root -> dotted directory names that exist without an __init__ (namespace packages)
        self.namespaces: dict[str, set[str]] = {r: set() for r in self.roots}
        self._by_name: dict[str, dict[uuid.UUID, ModuleEntry]] = {}
        self._by_file: dict[uuid.UUID, list[ModuleEntry]] = {}
        self._first_components: set[str] = set()

        for f in files:
            for root in self.roots:
                entry = self._entry(f, root)
                if entry is None:
                    continue
                current = self.names_by_root[root].get(entry.name)
                if current is None or self._rank(entry) < self._rank(current):
                    self.names_by_root[root][entry.name] = entry
        for root, names in self.names_by_root.items():
            for name, entry in names.items():
                self._by_name.setdefault(name, {})[entry.file_id] = entry
                self._by_file.setdefault(entry.file_id, []).append(entry)
                self._first_components.add(name.split(".")[0])
                parts = name.split(".")
                for i in range(1, len(parts)):
                    prefix = ".".join(parts[:i])
                    if prefix not in names:
                        self.namespaces[root].add(prefix)
                        self._first_components.add(parts[0])

    @staticmethod
    def _rank(e: ModuleEntry) -> tuple:
        return (0 if e.is_package else 1, 1 if e.is_stub else 0, e.path)

    def _compute_base(self, path: str) -> str:
        d = _dirname(path)
        while d and d in self._init_dirs:
            d = _dirname(d)
        return d

    def _entry(self, f: FileFacts, root: str) -> Optional[ModuleEntry]:
        prefix = root + "/" if root else ""
        if root and not f.path.startswith(prefix):
            return None
        parts = f.path[len(prefix):].split("/")
        stem, ext = _split_ext(parts[-1])
        if not ext:
            return None
        is_package = stem == _INIT
        parts = parts[:-1] + ([] if is_package else [stem])
        if not parts or not all(p.isidentifier() for p in parts):
            return None
        return ModuleEntry(f.file_id, f.path, root, ".".join(parts), is_package, ext == ".pyi")

    # ------------------------------------------------------------------ queries

    def base_of(self, path: str) -> str:
        return self._base[path]

    def lookup(self, name: str) -> list[ModuleEntry]:
        """Every file that provides `name` under any root, one entry per file, ordered by path."""
        return sorted(self._by_name.get(name, {}).values(), key=lambda e: e.path)

    def entries_of(self, file_id: uuid.UUID) -> list[ModuleEntry]:
        """The (root, dotted name) pairs under which one file can be imported."""
        return self._by_file.get(file_id, [])

    def in_root(self, root: str, name: str) -> Optional[ModuleEntry]:
        return self.names_by_root.get(root, {}).get(name)

    def namespace_roots(self, name: str) -> list[str]:
        return [r for r in self.roots if name in self.namespaces[r]]

    def is_internal_top(self, first_component: str) -> bool:
        """Some indexed module or namespace package starts with this name."""
        return first_component in self._first_components

    def package_of(self, path: str) -> tuple[str, list[str], bool]:
        """
        (root, package parts, namespace_fallback) of the package a file belongs to, for relative imports.
        Regular packages follow the __init__ chain. A file outside any regular package falls back to its
        directory path from the repository root (a namespace package); the caller records that as a caveat.
        """
        base = self._base[path]
        rel = path[len(base) + 1:] if base else path
        parts = rel.split("/")[:-1]
        if parts:
            return base, parts, False
        d = _dirname(path)
        if d:
            return "", d.split("/"), True
        return base, [], False
