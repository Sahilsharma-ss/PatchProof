"""Language -> resolver. A language is one class plus one line here (as for extractors)."""
from __future__ import annotations

import importlib
from typing import Optional

RESOLVER_CLASSES: dict[str, str] = {
    "python": "app.resolution.python.resolver:PythonResolver",
}


def resolver_class(language: str) -> Optional[type]:
    spec = RESOLVER_CLASSES.get(language)
    if spec is None:
        return None
    module, name = spec.split(":")
    return getattr(importlib.import_module(module), name)


def resolver_version(language: str) -> Optional[int]:
    cls = resolver_class(language)
    return None if cls is None else cls.version
