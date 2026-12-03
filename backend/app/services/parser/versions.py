"""
Version of the facts each extractor emits, per language.

Bump a language's number whenever its extractor starts emitting different or additional facts (a new
field, a fixed attribution, a changed classification). The scan then re-extracts every stored file of that
language whose `files.parser_version` is lower, even though its content hash is unchanged; without this a
parser improvement would never reach data that is already stored (an unchanged file is skipped).

Files stored before the marker existed have parser_version NULL, which counts as 1.

  python  2   R1 of reference resolution: lambda-body calls (`in_lambda`), global/nonlocal writes
              (`GLOBAL_WRITE`/`NONLOCAL_WRITE`), `global_declarations`, `nonlocal_declarations`,
              `class_keywords`, `value_callee`.
"""
from __future__ import annotations

BASELINE_VERSION = 1

PARSER_VERSIONS: dict[str, int] = {
    "python": 2,
    "javascript": 1,
    "typescript": 1,
    "java": 1,
    # registered in the parser manager but without an extractor yet
    "cpp": 1,
    "go": 1,
    "rust": 1,
}


def parser_version(language: str | None) -> int:
    return PARSER_VERSIONS.get(language or "", BASELINE_VERSION)


def is_stale(stored: int | None, language: str | None) -> bool:
    """True when a file was stored by an older extractor than the current one."""
    return (stored or BASELINE_VERSION) < parser_version(language)
