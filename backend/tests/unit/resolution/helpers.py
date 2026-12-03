"""Build a LayerView from a dict of files (real extractor + real row mapper) and look results up by statement."""
from __future__ import annotations

import textwrap
from pathlib import Path

from app.resolution.python.resolver import PythonResolver
from tests.benchmarks.resolution.harness.languages import PYTHON
from tests.benchmarks.resolution.harness.raw import load_facts


class World:
    def __init__(self, root: Path):
        self.facts = load_facts(root, PYTHON)
        self.view = self.facts.view
        self.resolver = PythonResolver(self.view)
        self.results = self.resolver.resolve_imports()
        self.call_results = self.resolver.resolve_calls()

    def imp(self, path: str, module: str, name: str | None = None, nth: int = 0):
        """The Resolution of the nth import row of `path` with this module (and imported name)."""
        rows = [i for i in self.view.imports.values()
                if self.view.path_of(i.file_id) == path and i.module == module and i.name == name]
        rows.sort(key=lambda i: i.line or 0)
        return self.results[rows[nth].import_id]

    def call(self, path: str, expr: str, nth: int = 0, line: int | None = None):
        """The Resolution of the nth call of `path` whose callee expression is `expr` (optionally on one line)."""
        sites = sorted((sid for sid in self.facts.call_ids if sid[0] == path and sid[3] == expr
                        and (line is None or sid[1] == line)), key=lambda sid: (sid[1], sid[4]))
        return self.call_results[self.facts.call_ids[sites[nth]]]

    def sym(self, r):
        """(path, qualified_name) of a resolved call's target."""
        s = self.view.symbols.get(r.target_symbol_id)
        return None if s is None else (self.view.path_of(s.file_id), s.qualified_name)

    def path(self, r, which="file"):
        if which == "file":
            return self.view.path_of(r.target_file_id) if r.target_file_id else None
        s = self.view.symbols.get(r.target_symbol_id)
        return None if s is None else (self.view.path_of(s.file_id), s.qualified_name)

    def cands(self, r):
        out = []
        for c in r.candidates:
            if c.symbol_id:
                s = self.view.symbols[c.symbol_id]
                out.append((self.view.path_of(s.file_id), s.qualified_name, s.start_line))
            else:
                out.append((self.view.path_of(c.file_id),))
        return sorted(out)


def world(tmp_path: Path, files: dict[str, str]) -> World:
    root = tmp_path / "repo"
    for rel, code in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(code).lstrip("\n"))     # line 1 = the first line of code
    return World(root)
