"""Attach the cross-language fact pass to an extractor instance without changing the extractor: `extract_source` is wrapped so that, after the language's
own extraction, the matching fact module adds its references and entities to the same FileInfo."""
from __future__ import annotations

from typing import Callable

from app.services.parser.models.parser_models import FileInfo


def _module_for(language: str) -> Callable[[FileInfo, str], None] | None:
    if language in ("javascript", "typescript"):
        from . import js_facts
        return js_facts.extract
    if language == "python":
        from . import py_facts
        return py_facts.extract
    if language == "java":
        from . import java_facts
        return java_facts.extract
    return None


def attach(extractor):
    fn = _module_for(getattr(extractor, "language", ""))
    if fn is None or getattr(extractor, "_crosslang_attached", False):
        return extractor
    original = extractor.extract_source

    def extract_source(source: str, file_path="<string>", encoding: str = "utf-8") -> FileInfo:
        info = original(source, file_path, encoding)
        if info is not None and not (info.parse_error and not (info.symbols or info.imports or info.module_calls or info.global_variables)):
            fn(info, source)
        return info

    extractor.extract_source = extract_source
    extractor._crosslang_attached = True
    return extractor
