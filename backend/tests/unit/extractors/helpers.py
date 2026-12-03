"""Shared helpers for the extractor tests."""
from __future__ import annotations

from pathlib import Path

from app.services.parser.extractors.java_extractor import JavaExtractor
from app.services.parser.extractors.javascript_extractor import JavaScriptExtractor
from app.services.parser.extractors.python_extractor import PythonExtractor
from app.services.parser.extractors.typescript_extractor import TypeScriptExtractor

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "extractors"

_EXTRACTORS = {"js": JavaScriptExtractor, "py": PythonExtractor,
               "ts": TypeScriptExtractor, "java": JavaExtractor}


def parse_fixture(lang: str, name: str):
    """FileInfo for tests/fixtures/extractors/<lang>/<name>."""
    path = FIXTURES / lang / name
    return _EXTRACTORS[lang]().extract_source(path.read_text(encoding="utf-8"), name)


def parse_source(lang: str, source: str, name: str):
    return _EXTRACTORS[lang]().extract_source(source, name)


def walk(symbols):
    for s in symbols:
        yield s
        yield from walk(s.children)


def by_name(info) -> dict:
    """qualified_name -> SymbolInfo (the first definition when a name repeats)."""
    out: dict = {}
    for s in walk(info.symbols):
        out.setdefault(s.qualified_name, s)
    return out


def call_names(symbol) -> list[str]:
    return [c.called_name for c in symbol.calls]


def all_calls(info) -> list:
    return [c for s in walk(info.symbols) for c in s.calls] + list(info.module_calls)
