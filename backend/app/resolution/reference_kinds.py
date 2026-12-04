"""
Vocabulary of `entity_references.ref_kind` (design doc 17). The column is free text; this registry is the single list of what an
extractor may emit and which resolver owns each kind (a kind has exactly one owner, so two resolvers never write the same row).
A new language registers its kinds here (or calls `register_kinds`), never by editing another owner's entry.

An extractor emits the FACT (kind, name as written, qualifier, line, dynamic flag, attributes); the owner resolves it.
"""
from __future__ import annotations

# The kinds themselves are registered by the package that owns them (app/resolution/<owner>/__init__.py), so this shared
# module names no language.
_registered: dict[str, dict[str, str]] = {}


def register_kinds(owner: str, kinds: dict[str, str]) -> None:
    """A language adds kinds of its own. A kind may not clash with one another owner defined."""
    taken = {k for o, ks in _registered.items() if o != owner for k in ks}
    clash = taken & set(kinds)
    if clash:
        raise ValueError(f"reference kind(s) already defined: {sorted(clash)}")
    _registered.setdefault(owner, {}).update(kinds)


def kinds_of(owner: str) -> tuple[str, ...]:
    return tuple(sorted(_registered.get(owner, {})))


def all_kinds() -> frozenset[str]:
    return frozenset(k for ks in _registered.values() for k in ks)


def owner_of(kind: str) -> str | None:
    return next((o for o, ks in _registered.items() if kind in ks), None)
