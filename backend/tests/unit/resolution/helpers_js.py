"""JavaScript twin of helpers.World: real extractor + real row mapper + the JavaScript resolver, no database."""
from __future__ import annotations

import textwrap
from pathlib import Path

from app.resolution.javascript.resolver import JavaScriptResolver
from tests.benchmarks.resolution.harness.languages import JAVASCRIPT
from tests.benchmarks.resolution.harness.raw import load_facts
from tests.unit.resolution.helpers import World


class JsWorld(World):
    def __init__(self, root: Path):                                  # noqa: no super().__init__: it builds a Python world
        self.facts = load_facts(root, JAVASCRIPT)
        self.view = self.facts.view
        self.resolver = JavaScriptResolver(self.view)
        self.results = self.resolver.resolve_imports()
        self.call_results = self.resolver.resolve_calls()
        self.hierarchy = self.resolver.resolve_hierarchy()
        self.classes = self.resolver.calls.classes

    def chain(self, path: str, qualname: str):
        ch = self.classes.chain(self.klass(path, qualname))
        return [c.qualified_name for c in ch.classes], ch.state


def jsworld(tmp_path: Path, files: dict[str, str]) -> JsWorld:
    root = tmp_path / "repo"
    for rel, code in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(code).lstrip("\n"))
    return JsWorld(root)


class TsWorld(JsWorld):
    def __init__(self, root: Path):                                  # noqa: the TypeScript twin of JsWorld
        from app.resolution.typescript.resolver import TypeScriptResolver
        from tests.benchmarks.resolution.harness.languages import TYPESCRIPT
        self.facts = load_facts(root, TYPESCRIPT)
        self.view = self.facts.view
        self.resolver = TypeScriptResolver(self.view)
        self.results = self.resolver.resolve_imports()
        self.call_results = self.resolver.resolve_calls()
        self.hierarchy = self.resolver.resolve_hierarchy()
        self.classes = self.resolver.calls.classes


def tsworld(tmp_path: Path, files: dict[str, str]) -> TsWorld:
    root = tmp_path / "repo"
    for rel, code in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(code).lstrip("\n"))
    return TsWorld(root)


class JavaWorld(JsWorld):
    def __init__(self, root: Path):                                  # noqa: the Java twin of JsWorld
        from app.resolution.java.resolver import JavaResolver
        from tests.benchmarks.resolution.harness.languages import JAVA
        self.facts = load_facts(root, JAVA)
        self.view = self.facts.view
        self.resolver = JavaResolver(self.view)
        self.results = self.resolver.resolve_imports()
        self.call_results = self.resolver.resolve_calls()
        self.hierarchy = self.resolver.resolve_hierarchy()
        self.engine = self.resolver.engine


def javaworld(tmp_path: Path, files: dict[str, str]) -> JavaWorld:
    root = tmp_path / "repo"
    for rel, code in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(code).lstrip("\n"))
    return JavaWorld(root)
