"""
Resolver registry: resolver name -> "module:Class". Shared code finds resolvers only here, by the languages they
declare (`LanguageResolver.languages`); a new language adds one entry (or calls `register_resolver`).
"""
from __future__ import annotations

import importlib
from typing import Iterable, Optional

from .base import LanguageResolver

RESOLVER_CLASSES: dict[str, str] = {
    "python": "app.resolution.python.resolver:PythonResolver",
    "javascript": "app.resolution.javascript.resolver:JavaScriptResolver",
    "typescript": "app.resolution.typescript.resolver:TypeScriptResolver",
    "java": "app.resolution.java.resolver:JavaResolver",
    "web": "app.resolution.web.resolver:WebResolver",
    "sql": "app.resolution.sql.resolver:SqlResolver",
    "cross": "app.resolution.cross.resolver:CrossResolver",
}


def register_resolver(name: str, spec: str) -> None:
    """Add (or replace) a resolver at run time, for plugins and tests. `spec` is "package.module:ClassName"."""
    RESOLVER_CLASSES[name] = spec


def load_resolver(name: str) -> Optional[type[LanguageResolver]]:
    spec = RESOLVER_CLASSES.get(name)
    if spec is None:
        return None
    module, cls_name = spec.split(":")
    cls = getattr(importlib.import_module(module), cls_name)
    if not (isinstance(cls, type) and issubclass(cls, LanguageResolver)):
        raise TypeError(f"{spec} is not a LanguageResolver")
    return cls


def resolvers_for(languages: Iterable[str]) -> list[type[LanguageResolver]]:
    """The registered resolvers that own at least one of these file languages, in registry order."""
    wanted = set(languages)
    out = []
    for name in RESOLVER_CLASSES:
        cls = load_resolver(name)
        if cls is not None and wanted & set(cls.languages):
            out.append(cls)
    return out


def resolver_for_language(language: str) -> Optional[type[LanguageResolver]]:
    found = resolvers_for([language])
    return found[0] if found else None
