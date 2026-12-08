"""
Single source of truth for every controlled vocabulary stored in the database.

The same tuples are used by the CHECK constraints in the models and by the
Python code that writes the values, so the two cannot drift apart.
"""
from __future__ import annotations

from sqlalchemy import CheckConstraint

USER_ROLES = ("OWNER", "MEMBER")

SNAPSHOT_KINDS = ("MAIN", "PR", "REBUILD", "RETIRED")
SNAPSHOT_STATUSES = ("BUILDING", "READY", "FAILED", "DISCARDED")

SCAN_TYPES = ("FULL", "INCREMENTAL", "PR_OVERLAY")
SCAN_STATUSES = (
    "QUEUED",
    "RUNNING",
    "COMPLETED",
    "COMPLETED_WITH_ERRORS",
    "FAILED",
    "CANCELLED",
)

# BASE = a row of the MAIN layer. The others only appear in a PR layer.
CHANGE_TYPES = ("BASE", "ADDED", "MODIFIED", "DELETED", "RENAMED")
# PARSED   parsed cleanly
# PARTIAL  the parser reported a syntax error but still recovered symbols/imports from the rest
#          of the file (parse_error holds the message); the data is usable but may be incomplete
# FAILED   nothing could be extracted
PARSE_STATUSES = ("PARSED", "PARTIAL", "FAILED", "UNSUPPORTED", "SKIPPED")

# Confidence of a link between a reference and its target.
#   PENDING    not resolved yet (new row, or its target was re-indexed)
#   EXACT      proven by scope / import
#   INFERRED   a single plausible target
#   AMBIGUOUS  several candidates, none linked
#   EXTERNAL   third-party or standard library
#   UNRESOLVED could not be determined
RESOLUTIONS = ("PENDING", "EXACT", "INFERRED", "AMBIGUOUS", "EXTERNAL", "UNRESOLVED")

# Calls and imports have their own tables; these are the derived edges.
RELATIONSHIP_TYPES = (
    "INHERITS",
    "IMPLEMENTS",
    "OVERRIDES",
    "TESTS",
    "REFERENCES",
    "EXPORTS",
    # derived by the web resolver: a CSS selector statically matches an HTML / JSX element (docs/17)
    "STYLES",
    # derived by the cross-language resolver: a CSS selector may style a JSX / TSX element of a component that imports its stylesheet
    "STYLES_JSX",
)

# Entity types stored in `symbols.symbol_type` for the non-programming languages. `symbol_type` is free text (no CHECK),
# so a language adds types without a migration; this tuple is documentation and the frontend's vocabulary.
HTML_ENTITY_TYPES = ("HTML_ELEMENT", "HTML_FORM", "HTML_INPUT", "HTML_SCRIPT", "HTML_STYLE", "JSX_ELEMENT")
CSS_ENTITY_TYPES = ("CSS_RULE", "CSS_SELECTOR", "CSS_AT_RULE", "CSS_KEYFRAMES", "CSS_FONT_FACE", "CSS_CUSTOM_PROPERTY",
                    "CSS_LAYER")
SQL_ENTITY_TYPES = ("SQL_DATABASE", "SQL_SCHEMA", "SQL_TABLE", "SQL_COLUMN", "SQL_CONSTRAINT", "SQL_INDEX", "SQL_VIEW",
                    "SQL_MATERIALIZED_VIEW", "SQL_FUNCTION", "SQL_PROCEDURE", "SQL_TRIGGER", "SQL_SEQUENCE", "SQL_ENUM",
                    "SQL_TYPE", "SQL_POLICY", "SQL_STATEMENT", "SQL_MIGRATION", "SQL_EMBEDDED_QUERY")

UNRESOLVED_REFERENCE_STATUSES = ("UNRESOLVED", "AMBIGUOUS", "EXTERNAL", "RESOLVED")


def in_check(column: str, values: tuple[str, ...], name: str) -> CheckConstraint:
    """CHECK (column IN (...)) built from one of the tuples above."""
    listed = ", ".join(f"'{v}'" for v in values)
    return CheckConstraint(f"{column} IN ({listed})", name=name)
