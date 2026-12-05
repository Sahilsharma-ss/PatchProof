"""
Language-aware semantic hashes (docs/23 correction 6). `semantic_hash(path, language, data)` is equal for two versions of
a source file exactly when they differ only in comments, whitespace between tokens and formatting, for the languages where
that can be established. Anything else returns None ("cannot establish equivalence"), and the caller must then NOT prune.

What counts as equal, per language:
  * Python: `ast.dump` of the parsed module (no positions). Comments, blank lines, spacing and parenthesisation of
    expressions vanish; docstrings and every string are kept (they are readable at run time).
  * JavaScript, TypeScript, Java: the tree-sitter syntax tree, pre-order, with the type of every node and the text of every
    leaf, comments removed. Structure is part of the hash (a changed line break that moves a statement boundary changes the
    tree), strings, template literals and JSX text are leaves and are kept verbatim.
A file that does not parse cleanly, or a language not listed, has no semantic hash. Nothing here assumes that whitespace
or comments are irrelevant in general.
"""
from __future__ import annotations

import ast
import hashlib

_COMMENTS = frozenset({"comment", "line_comment", "block_comment", "html_comment"})
_PARSERS: dict = {}


def _ts_parser(kind: str):
    if kind in _PARSERS:
        return _PARSERS[kind]
    from tree_sitter import Language, Parser
    if kind == "javascript":
        import tree_sitter_javascript as m
        lang = m.language()
    elif kind == "java":
        import tree_sitter_java as m
        lang = m.language()
    elif kind in ("typescript", "tsx"):
        import tree_sitter_typescript as m
        lang = m.language_tsx() if kind == "tsx" else m.language_typescript()
    else:
        raise KeyError(kind)
    _PARSERS[kind] = Parser(Language(lang))
    return _PARSERS[kind]


def _walk_hash(root) -> str | None:
    h = hashlib.sha256()
    stack = [(root, False)]
    while stack:
        node, leaving = stack.pop()
        if leaving:
            h.update(b")")
            continue
        if node.type in _COMMENTS:
            continue
        if node.type == "ERROR" or node.is_missing:
            return None
        h.update(b"(" + node.type.encode())
        if node.child_count == 0:
            h.update(b":" + (node.text or b""))
        stack.append((node, True))
        for child in reversed(node.children):
            stack.append((child, False))
    return h.hexdigest()


def semantic_hash(path: str, language: str | None, data: bytes) -> str | None:
    try:
        if language == "python":
            return hashlib.sha256(ast.dump(ast.parse(data.decode("utf-8"))).encode()).hexdigest()
        kind = {"javascript": "javascript", "java": "java"}.get(language or "")
        if language == "typescript":
            kind = "tsx" if path.endswith(".tsx") else "typescript"
        if kind is None:
            return None
        tree = _ts_parser(kind).parse(data)
        if tree.root_node.has_error:
            return None
        return _walk_hash(tree.root_node)
    except Exception:                                     # noqa: BLE001 - cannot establish equivalence
        return None
