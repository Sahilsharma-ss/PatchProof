"""
Per-language facts about an extractor that shared code must not hardcode (one entry per language; a new
language adds a line here and in `EXTRACTOR_CLASSES`, nothing else in the shared pipeline):

  PARSER_VERSIONS  version of the facts the extractor emits (below)
  LINE_RULES       how the extractor counts lines: "universal" = \\r\\n, \\r and \\n all end a line (Python's
                   rule), anything else/default = \\n only (tree-sitter). Source slicing in retrieval uses the SAME
                   rule so stored line numbers address the right bytes.

Version of the facts each extractor emits, per language.

  asset  1   web assets are indexed as path-only rows (no entities).
  html, css, sql  1   first version: entities (symbols with `attributes`) and `references` (docs/17).

  javascript/typescript 6   M1 closure: the masked retry is accepted only if every blanked byte sits in the construct it is meant for
              (`type_parameters`, `jsx_text`), so invalid code such as `f(a, in x)` keeps its syntax error; the module docstring
              is read from the original source, not the masked copy; the ampersand scan is linear on every input.
  javascript/typescript 5   M1: a file the grammar rejects only because of valid syntax it does not know (TypeScript
              variance annotations `<out T>`, a bare `&` in JSX text) is re-parsed on a same-length masked copy, so such files
              are PARSED instead of PARTIAL; stored rows of these languages are re-extracted.

  python 5, javascript/typescript 4, java 3   cross-language facts (docs/17): DOM lookups, classList, CSS modules, style imports, JSX elements, embedded
              SQL and explicit ORM mappings are added as `references` / entities by the crosslang pass; the language's own facts are unchanged.

  java  2   Java reference resolution: calls record the lambda parameter names around them (`lambda_params`) and the
            pseudo name "<anonymous>" when they sit in an anonymous class or enum-constant body; pattern variables
            (`instanceof T x`, `case T x`) are stored as LOCAL variables of kind PATTERN.
  javascript, typescript  3   class fields declared in the class body (`x = new Y()`, `x: T;`) are stored as instance
              attributes (they were dropped when no method assigned them).
  javascript, typescript  2   J0 of JavaScript reference resolution: imports carry `kind` (import, reexport, require,
              dynamic); namespace imports keep their alias (`import * as ns`, `export * as ns from`); files carry
              `module_system` (esm, cjs, mixed) and `exports_opaque`; calls inside inline callbacks record the
              callbacks' parameter names in `lambda_params` (they hide outer names).

Bump a language's number whenever its extractor starts emitting different or additional facts (a new
field, a fixed attribution, a changed classification). The scan then re-extracts every stored file of that
language whose `files.parser_version` is lower, even though its content hash is unchanged; without this a
parser improvement would never reach data that is already stored (an unchanged file is skipped).

Files stored before the marker existed have parser_version NULL, which counts as 1.

  python  4   R3: calls record the loop variables of enclosing comprehensions (`comprehension_vars`); `case`
              captures are stored as MATCH variables
  python  3   R3: calls in a lambda body record the lambda's own parameter names (`lambda_params`)
  python  2   R1 of reference resolution: lambda-body calls (`in_lambda`), global/nonlocal writes
              (`GLOBAL_WRITE`/`NONLOCAL_WRITE`), `global_declarations`, `nonlocal_declarations`,
              `class_keywords`, `value_callee`.
"""
from __future__ import annotations

BASELINE_VERSION = 1

PARSER_VERSIONS: dict[str, int] = {
    "asset": 1,
    "html": 1,
    "css": 1,
    "sql": 1,
    "python": 5,
    "javascript": 6,
    "typescript": 6,
    "java": 3,
    # registered in the parser manager but without an extractor yet
    "cpp": 1,
    "go": 1,
    "rust": 1,
}


LINE_RULES: dict[str, str] = {
    "python": "universal",
}
DEFAULT_LINE_RULE = "lf"


def line_rule(language: str | None) -> str:
    return LINE_RULES.get((language or "").lower(), DEFAULT_LINE_RULE)


def parser_version(language: str | None) -> int:
    return PARSER_VERSIONS.get(language or "", BASELINE_VERSION)


def is_stale(stored: int | None, language: str | None) -> bool:
    """True when a file was stored by an older extractor than the current one."""
    return (stored or BASELINE_VERSION) < parser_version(language)
