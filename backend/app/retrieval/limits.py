"""Every bound the retrieval layer enforces, in one place."""
from __future__ import annotations

from .errors import InvalidArgument

# Pagination (offset-based, bounded).
DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200
MAX_OFFSET = 10_000

# Search input and cost.
MAX_QUERY_LENGTH = 100
MIN_FUZZY_LENGTH = 3
FUZZY_SIMILARITY_THRESHOLD = 0.3
FUZZY_CANDIDATE_CAP = 1_000

# Symbol views.
OUTLINE_MAX_SYMBOLS = 2_000
DETAIL_MAX_CHILDREN = 200
DETAIL_MAX_VARIABLES = 500
VARIABLE_VALUE_MAX_CHARS = 200
SEARCH_MODES = ("auto", "exact", "prefix", "substring", "fuzzy", "text")

# Raw references.
CALL_ARGUMENT_MAX_COUNT = 50
CALL_ARGUMENT_MAX_CHARS = 200
CALL_NAME_MAX_CHARS = 200

# Resolved relationships (R7).
RELATED_MAX = 100                  # overriding methods, subclasses, possible dependents shown per response
CALLEE_MAX_TARGETS = 200
CALLEE_MAX_EXTERNAL = 100
CALLEE_LINES_SHOWN = 10
CANDIDATES_SHOWN = 10
CAVEATS_SHOWN = 10
FILE_IMPORTS_MAX = 5_000           # imports read per file when grouping its dependencies

# Dependency graph (GET /graph)
GRAPH_DEFAULT_NODES = 150
GRAPH_MAX_NODES = 300              # nodes drawn per response; more is reported as truncated, never silently cut
GRAPH_MAX_DEPTH = 3
GRAPH_EDGE_ROWS_MAX = 50_000       # aggregated edge rows read per kind

# Entities (HTML, CSS, SQL, cross-language)
ENTITY_ATTRIBUTES_MAX_BYTES = 16_384
ENTITY_RELATIONS_MAX = 100
ENTITY_REF_ATTRIBUTE_VALUE_MAX_CHARS = 200

# Per-request database time limit.
STATEMENT_TIMEOUT_MS = 5_000

# Source retrieval.
SOURCE_DEFAULT_BYTES = 256 * 1024        # returned when no range is given
SOURCE_HARD_BYTES = 1024 * 1024          # never returned in one response
SOURCE_MAX_BLOB_BYTES = 8 * 1024 * 1024  # larger files are refused without being read
SOURCE_MAX_LINES = 2_000
GIT_READ_TIMEOUT_SECONDS = 30
SYMBOL_SOURCE_MAX_LINES = 500
SYMBOL_CONTEXT_MAX_LINES = 50
BINARY_SNIFF_BYTES = 8 * 1024

# Paths.
MAX_PATH_BYTES = 4_096


def _as_int(value, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidArgument(f"{name} must be an integer.")
    return value


def validate_page(limit, offset) -> tuple[int, int]:
    """
    (limit, offset) -> sanitized values.
      limit  None -> default; below 1 is an error; above the maximum is clamped (the response reports
             the limit actually used).
      offset None -> 0; negative is an error; beyond MAX_OFFSET is refused (deep paging is not supported).
    """
    limit = DEFAULT_PAGE_SIZE if limit is None else _as_int(limit, "limit")
    if limit < 1:
        raise InvalidArgument("limit must be at least 1.")
    limit = min(limit, MAX_PAGE_SIZE)

    offset = 0 if offset is None else _as_int(offset, "offset")
    if offset < 0:
        raise InvalidArgument("offset must not be negative.")
    if offset > MAX_OFFSET:
        raise InvalidArgument(f"offset must not exceed {MAX_OFFSET}.")
    return limit, offset
