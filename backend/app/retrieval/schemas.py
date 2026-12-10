"""
Response models shared by the HTTP routes and by agents (`model_dump()` gives plain JSON).

Common pieces only live here in R0; each later phase adds its own models.
"""
from __future__ import annotations

from datetime import datetime
from typing import Generic, Literal, Optional, TypeVar

from pydantic import BaseModel, ConfigDict

T = TypeVar("T")

ParseStatus = Literal["PARSED", "PARTIAL", "FAILED", "UNSUPPORTED", "SKIPPED"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SnapshotRef(_Model):
    """Which snapshot, and which commit, a response was read from."""
    kind: str
    status: str
    commit_sha: Optional[str] = None
    branch_name: Optional[str] = None
    indexed_at: Optional[datetime] = None


class PageInfo(_Model):
    limit: int
    offset: int
    returned: int
    has_more: bool
    total: Optional[int] = None          # only filled when the caller asked for it


class ParseQuality(_Model):
    """
    How trustworthy the data extracted from a file is. PARTIAL means the parser hit a syntax error but
    recovered the rest: the data is usable but may be incomplete. `complete` is true only for PARSED.
    """
    status: ParseStatus
    complete: bool
    message: Optional[str] = None

    @classmethod
    def of(cls, status: str, error: Optional[str]) -> "ParseQuality":
        return cls(status=status, complete=status == "PARSED", message=error or None)


class Envelope(_Model, Generic[T]):
    """`snapshot` is null only for repository-level answers when no snapshot exists yet."""
    snapshot: Optional[SnapshotRef] = None
    data: T
    page: Optional[PageInfo] = None


# ----------------------------------------------------------------------------- R1


class RepositoryInfo(_Model):
    github_repo_id: int
    full_name: str
    name: str
    description: Optional[str] = None
    default_branch: Optional[str] = None
    visibility: Optional[str] = None
    last_fetched_at: Optional[datetime] = None
    index_health: Optional[str] = None    # OK | DEGRADED | REBUILDING (DEGRADED: the last index run failed or could not resolve)


class Counts(_Model):
    """What the knowledge base holds for the snapshot. Calls and imports are raw extracted references."""
    files_total: int
    files_by_language: dict[str, int]
    files_by_parse_status: dict[str, int]
    symbols_total: int
    symbols_by_type: dict[str, int]
    calls_total: int
    calls_by_resolution: dict[str, int]
    imports_total: int
    imports_by_resolution: dict[str, int]


class SourceProbe(_Model):
    """
    Whether Git can currently provide source for the snapshot. Not checked unless asked: it is a request-time
    probe of the clone, not part of the database transaction, and can change at any moment.
    """
    checked: bool = False
    available: Optional[bool] = None
    reason: Optional[str] = None


class ScanSummary(_Model):
    scan_id: str
    scan_type: str
    status: str
    snapshot_kind: str
    pr_number: Optional[int] = None
    from_commit_sha: Optional[str] = None
    to_commit_sha: Optional[str] = None
    started_at: datetime
    completed_at: Optional[datetime] = None
    duration_seconds: Optional[float] = None
    files_added: int
    files_updated: int
    files_unchanged: int
    files_deleted: int
    files_failed: int
    error_message: Optional[str] = None   # safe for display: no SQL or parameters (details are in the backend log)
    resolution_failed: bool = False       # facts were stored but reference resolution failed; references stay pending


class ParseProblem(_Model):
    file_path: str
    language: Optional[str] = None
    parse_status: ParseStatus
    quality: ParseQuality
    line_count: Optional[int] = None


class ScanDetail(_Model):
    scan: ScanSummary
    # Per-scan file results are not stored; these describe the snapshot as it is NOW, not as of this scan.
    problems_scope: Literal["CURRENT_SNAPSHOT"] = "CURRENT_SNAPSHOT"
    current_problem_counts: dict[str, int]
    current_problem_files: list[ParseProblem]
    current_problem_files_truncated: bool


class RepositorySummary(_Model):
    repository: RepositoryInfo
    snapshot_state: str                   # NOT_STARTED | BUILDING | READY | FAILED | DISCARDED
    counts: Optional[Counts] = None       # only for a READY snapshot
    last_scan: Optional[ScanSummary] = None
    resolution: Optional["ResolutionCoverage"] = None     # only for a READY snapshot (R7)


class SnapshotInfo(_Model):
    snapshot_id: str
    kind: str
    status: str
    commit_sha: Optional[str] = None
    branch_name: Optional[str] = None
    created_at: Optional[datetime] = None
    ready_at: Optional[datetime] = None
    last_scan: Optional[ScanSummary] = None
    source: SourceProbe


# ----------------------------------------------------------------------------- R2


class FileEntry(_Model):
    path: str
    name: str
    extension: Optional[str] = None
    language: Optional[str] = None
    size_bytes: Optional[int] = None
    line_count: Optional[int] = None
    is_test: bool
    module_name: Optional[str] = None
    package_name: Optional[str] = None
    blob_sha: Optional[str] = None           # git id of the bytes the indexer read: SOURCE identity only. Present for FAILED files too; whether facts exist is `parse.status`/`parse.complete`, never inferred from blob_sha
    parse: ParseQuality


class FileDetail(FileEntry):
    exports: list[str] = []
    export_targets: dict[str, str] = {}
    directives: list[str] = []
    encoding: Optional[str] = None
    module_docstring: Optional[str] = None
    has_main: bool = False
    symbol_count: int
    jsx_element_count: int = 0                # JSX / TSX elements of a component file, counted apart from symbol_count
    import_count: int
    call_count: int


class DirectoryNode(_Model):
    name: str
    path: str
    file_count: int                          # files below this directory, at any depth


class DirectoryListing(_Model):
    path: str                                # "" is the repository root
    directories: list[DirectoryNode]
    files: list[FileEntry]


# ----------------------------------------------------------------------------- R3


class SymbolBrief(_Model):
    symbol_id: str
    name: str
    qualified_name: str
    type: str
    file_path: str
    language: Optional[str] = None
    start_line: Optional[int] = None
    end_line: Optional[int] = None
    visibility: Optional[str] = None
    is_test: bool = False
    parent_symbol_id: Optional[str] = None
    parse: ParseQuality                       # quality of the file the symbol came from


class SymbolCandidate(SymbolBrief):
    """A symbol found by (path, qualified_name). The qualified name is NOT unique: see SymbolMatches."""
    definition_index: int                     # 0 for the first definition of the name in the file, then 1, 2, ...
    decorated_start_line: Optional[int] = None
    signature: Optional[str] = None
    body_hash: Optional[str] = None


class SymbolMatches(_Model):
    path: str
    qualified_name: str
    matches: list[SymbolCandidate]
    ambiguous: bool                           # more than one definition has this name in this file


class SymbolNode(SymbolBrief):
    children: list["SymbolNode"] = []


class SymbolOutline(_Model):
    path: str
    parse: ParseQuality
    symbols: list[SymbolBrief] = []           # flat, in source order (empty when `tree` was requested)
    tree: Optional[list[SymbolNode]] = None
    returned: int
    truncated: bool                           # the file has more symbols than the outline limit


class ParameterDetail(_Model):
    position: int
    name: str
    type: Optional[str] = None
    default: Optional[str] = None
    kind: Optional[str] = None
    is_optional: bool = False


class VariableDetail(_Model):
    name: str
    type: Optional[str] = None
    scope: str
    line: Optional[int] = None
    kind: Optional[str] = None
    is_constant: bool = False
    is_final: bool = False
    value: Optional[str] = None
    defined_in: Optional[str] = None


class SymbolMetadata(_Model):
    """Language-specific facts the extractors recorded, restricted to a documented set of keys."""
    tags: list[str] = []
    modifiers: list[str] = []
    decorators: list[str] = []
    base_classes: list[str] = []
    interfaces: list[str] = []
    type_parameters: list[str] = []
    raises: list[str] = []
    handled_exceptions: list[str] = []
    free_names: list[str] = []
    free_name_kinds: dict[str, str] = {}
    free_name_candidates: dict[str, list[str]] = {}
    accessed_attributes: list[str] = []
    exported_as: list[str] = []


class SymbolDetail(SymbolBrief):
    signature: Optional[str] = None
    return_type: Optional[str] = None
    docstring: Optional[str] = None
    decorated_start_line: Optional[int] = None
    definition_index: int
    complexity: Optional[int] = None
    body_hash: Optional[str] = None
    is_public: Optional[bool] = None
    parameters: list[ParameterDetail]
    parent: Optional[SymbolBrief] = None
    children: Optional[list[SymbolBrief]] = None
    children_truncated: bool = False
    variables: Optional[list[VariableDetail]] = None
    variables_truncated: bool = False
    metadata: SymbolMetadata
    raw_call_count: int                       # calls made inside this symbol (raw, unresolved references)


SymbolNode.model_rebuild()


# ----------------------------------------------------------------------------- R4

# A reference counts as resolved only when a resolver stored one of these results AND a target. Matching names never do.
RESOLVED_STATES = ("EXACT", "INFERRED")


class CallFlags(_Model):
    is_await: bool = False
    is_constructor: bool = False
    is_super_call: bool = False
    is_self_call: bool = False
    is_method_ref: bool = False


class RawCall(_Model):
    """
    A call site exactly as the parser extracted it. This is NOT a relationship between two symbols:
    `called_name` is text, and `resolved` is true only if a resolver stored a result for this very call.
    """
    reference_kind: Literal["RAW"] = "RAW"
    call_id: str
    called_name: str
    receiver: Optional[str] = None
    callee_expr: Optional[str] = None
    call_kind: Optional[str] = None
    line: Optional[int] = None
    column_byte: Optional[int] = None         # 0-based offset in UTF-8 BYTES within the line
    arguments: list[str] = []
    arg_count: Optional[int] = None
    keyword_names: list[str] = []
    flags: CallFlags
    source_symbol_id: Optional[str] = None    # null = the call is at file (module) level
    source_symbol: Optional[str] = None
    file_path: str
    resolution: str                           # PENDING, EXACT, INFERRED, AMBIGUOUS, EXTERNAL, UNRESOLVED
    resolved: bool
    resolution_method: Optional[str] = None
    target_symbol_id: Optional[str] = None    # only present when `resolved`
    candidate_count: Optional[int] = None
    parse: ParseQuality


class RawImport(_Model):
    reference_kind: Literal["RAW"] = "RAW"
    import_id: str
    module: str
    imported_name: Optional[str] = None
    alias: Optional[str] = None
    line: Optional[int] = None
    is_star: bool = False
    is_relative: bool = False
    relative_level: int = 0
    is_static: bool = False
    is_conditional: bool = False
    is_type_checking: bool = False
    scope: Optional[str] = None
    resolved_module: Optional[str] = None
    candidate_modules: list[str] = []
    file_path: str
    resolution: str
    resolved: bool
    resolution_method: Optional[str] = None
    parse: ParseQuality


class CallSiteSearch(_Model):
    name: str
    match_basis: Literal["NAME_ONLY"] = "NAME_ONLY"
    warning: str = ("These are call sites whose called name equals the query. They are not verified callers of "
                    "any symbol: a name can refer to different functions in different places.")
    sites: list[RawCall]


# ----------------------------------------------------------------------------- R5


class SourceSlice(_Model):
    """
    A range of whole lines of one file as stored in Git at the indexed commit.

    LINE-GRANULAR: the unit is the line. Symbols carry line numbers only (no byte offsets), so a symbol's
    source is the whole of its lines, which may include other code sharing a line (`a(); b()`), and
    `body_hash` cannot be re-verified from it. `text` keeps the original line terminators.
    """
    line_granular: bool = True
    path: str
    language: Optional[str] = None
    commit_sha: str
    blob_sha: str                              # id of the content actually returned
    integrity: Literal["VERIFIED", "MISMATCH", "UNVERIFIED"]
    encoding: str                              # codec used to decode
    decoding_lossy: bool = False               # some bytes were not valid in that codec and became U+FFFD
    line_rule: Literal["python", "lf"]         # how lines were split (same rule as the extractor)
    requested_start_line: int
    requested_end_line: Optional[int] = None
    start_line: int                            # returned range, 1-based inclusive
    end_line: int
    total_lines: int
    truncated: bool                            # the request was cut by a limit
    lines_omitted: int                         # requested lines not returned because of a limit
    text: str
    parse: Optional[ParseQuality] = None


class SymbolSource(SourceSlice):
    symbol_id: str
    qualified_name: str
    symbol_type: str
    symbol_start_line: int                     # the symbol's own range (decorators included when known)
    symbol_end_line: int
    context_before: int                        # extra lines returned before / after the symbol
    context_after: int


# ----------------------------------------------------------------------------- R7: resolved relationships
#
# Everything below is built from STORED resolver results and never from names. Only EXACT and INFERRED references
# with a stored target count as relationships; AMBIGUOUS, EXTERNAL, UNRESOLVED and PENDING are reported separately and
# are never merged into "callers" or "callees". An INFERRED relationship carries its caveats: it is an inference.


class SymbolRef(_Model):
    """A symbol, minimally: enough to name it and open it."""
    symbol_id: str
    qualified_name: str
    type: str
    file_path: str
    start_line: int


class ResolvedCall(_Model):
    reference_kind: Literal["RESOLVED_CALL"] = "RESOLVED_CALL"
    call_id: str
    line: Optional[int] = None
    column_byte: Optional[int] = None
    callee_expr: Optional[str] = None
    call_kind: Optional[str] = None
    caller: Optional[SymbolRef] = None            # null = the call is at file (module) level
    caller_file_path: str
    caller_is_test: bool
    resolution: Literal["EXACT", "INFERRED"]
    method: Optional[str] = None                   # how it was resolved (import_from, self_method, constructor, ...)
    caveats: list[str] = []                        # what an INFERRED result assumes (e.g. inferred_receiver_type)
    parse: ParseQuality                            # of the caller's file: PARTIAL files cap results at INFERRED


class CallersResult(_Model):
    symbol: SymbolRef
    basis: Literal["RESOLVED"] = "RESOLVED"
    callers: list[ResolvedCall]
    totals: dict[str, int]                         # EXACT / INFERRED counts over ALL callers (not just this page)
    overridden_by: list[SymbolRef] = []            # subclass methods that override this method (OVERRIDES edges)
    overrides: list[SymbolRef] = []                # the ancestor method this one overrides
    note: str = ("Callers are calls that a resolver tied to this exact symbol with evidence. A call through a base "
                 "class or a typed receiver may reach an overriding method instead: see `overridden_by`. Ambiguous "
                 "and unresolved calls are not included; see possible-callers and the summary coverage.")


class PossibleCall(_Model):
    reference_kind: Literal["POSSIBLE_CALL"] = "POSSIBLE_CALL"
    call_id: str
    line: Optional[int] = None
    callee_expr: Optional[str] = None
    caller: Optional[SymbolRef] = None
    caller_file_path: str
    reason: Optional[str] = None                   # why it is ambiguous (multiple_roots, union_type, ...)
    candidate_count: Optional[int] = None
    candidates: list[SymbolRef] = []               # the alternatives (this symbol is one of them)
    parse: ParseQuality


class PossibleCallersResult(_Model):
    symbol: SymbolRef
    basis: Literal["AMBIGUOUS_CANDIDATE"] = "AMBIGUOUS_CANDIDATE"
    possible_callers: list[PossibleCall]
    note: str = ("Each of these calls is ambiguous: a resolver proved it reaches one of several symbols, this one "
                 "among them, and could not tell which. None of them is a verified caller.")


class CalleeTarget(_Model):
    symbol: SymbolRef
    call_count: int
    exact_count: int
    inferred_count: int
    lines: list[int] = []                          # call lines inside the caller (first few)


class ExternalCallee(_Model):
    qualname: str                                  # e.g. os.path.join
    origin: Optional[str] = None                   # builtin | stdlib | third_party
    call_count: int


class CalleesResult(_Model):
    symbol: SymbolRef
    basis: Literal["RESOLVED"] = "RESOLVED"
    total_calls: int                               # raw calls made directly inside this symbol (nested symbols excluded)
    resolved: list[CalleeTarget]
    resolved_truncated: bool = False
    external: list[ExternalCallee]
    external_truncated: bool = False
    ambiguous_count: int
    unresolved_by_reason: dict[str, int]
    pending_count: int                             # no resolver result yet (not resolved, not unresolved)


class BaseEntry(_Model):
    index: Optional[int] = None                    # position in the class header when known
    text: str                                      # as written in the source
    status: str                                    # EXACT | INFERRED | EXTERNAL | AMBIGUOUS | UNRESOLVED
    symbol: Optional[SymbolRef] = None             # only for EXACT / INFERRED
    method: Optional[str] = None
    line: Optional[int] = None


class HierarchyResult(_Model):
    symbol: SymbolRef
    basis: Literal["RESOLVED"] = "RESOLVED"
    bases: list[BaseEntry]
    subclasses: list[SymbolRef]
    subclasses_truncated: bool = False
    overrides: list[SymbolRef]
    overridden_by: list[SymbolRef]
    overridden_by_truncated: bool = False


class FileDependency(_Model):
    file_path: str
    language: Optional[str] = None
    import_count: int
    lines: list[int] = []
    statuses: dict[str, int]                       # EXACT / INFERRED counts of the imports behind this edge
    parse: ParseQuality


class ExternalDependency(_Model):
    module: str                                    # the external module / qualified name as resolved
    origin: Optional[str] = None
    import_count: int


class AmbiguousImport(_Model):
    line: Optional[int] = None
    module: str
    reason: Optional[str] = None
    candidate_paths: list[str] = []


class FileDependenciesResult(_Model):
    path: str
    basis: Literal["RESOLVED"] = "RESOLVED"
    total_imports: int
    dependencies: list[FileDependency]
    external: list[ExternalDependency]
    ambiguous: list[AmbiguousImport]
    unresolved_by_reason: dict[str, int]
    pending_count: int


class FileDependentsResult(_Model):
    path: str
    basis: Literal["RESOLVED"] = "RESOLVED"
    dependents: list[FileDependency]               # files whose imports were resolved to this file
    possible_dependents: list[FileDependency]      # files with an ambiguous import that lists this file as a candidate
    possible_truncated: bool = False


class EvidenceTarget(_Model):
    symbol: Optional[SymbolRef] = None
    file_path: Optional[str] = None


class ReferenceEvidence(_Model):
    """One reference exactly as stored, with the resolver's evidence document (paths, names, lines; no code)."""
    reference_kind: Literal["CALL", "IMPORT"]
    reference_id: str
    file_path: str
    line: Optional[int] = None
    expression: Optional[str] = None               # callee expression / imported module
    source_symbol: Optional[SymbolRef] = None
    resolution: str
    resolved: bool
    reason_code: Optional[str] = None
    method: Optional[str] = None
    resolver_version: Optional[int] = None
    resolved_at: Optional[datetime] = None
    target: Optional[EvidenceTarget] = None
    candidate_count: Optional[int] = None
    candidates: list[EvidenceTarget] = []
    evidence: Optional[dict] = None                # null while PENDING
    parse: ParseQuality


class ReferenceCoverage(_Model):
    total: int
    by_status: dict[str, int]
    reasons: dict[str, int]                        # why UNRESOLVED / AMBIGUOUS references are not linked
    classified_fraction: Optional[float] = None    # (EXACT+INFERRED+EXTERNAL) / references with a resolver result
    affected_by_incomplete_files: int = 0          # unresolved because of PARTIAL / FAILED data (partial_file, module_*)
    pending_by_language: dict[str, int] = {}       # references nobody has attempted (e.g. a language without a resolver)


class HierarchyCoverage(_Model):
    edges_by_type: dict[str, int]
    bases_not_linked_by_status: dict[str, int]     # EXTERNAL / AMBIGUOUS / UNRESOLVED base-class references


class EntityReferenceCoverage(ReferenceCoverage):
    """Coverage of the references of HTML, CSS, SQL and cross-language entities (design doc 17), additionally grouped by reference kind."""
    by_kind: dict[str, dict[str, int]] = {}        # reference kind -> status -> count
    edges_by_type: dict[str, int] = {}             # derived edges (STYLES, STYLES_JSX)


class ResolutionCoverage(_Model):
    """How much of the snapshot's references are resolved, and why the rest is not. Measured on stored results only."""
    calls: ReferenceCoverage
    imports: ReferenceCoverage
    hierarchy: HierarchyCoverage
    resolver_versions: dict[str, int]              # resolver version -> references written by it
    entity_references: Optional[EntityReferenceCoverage] = None     # absent when the snapshot has none (a repository of programming languages only)


RepositorySummary.model_rebuild()


# ----------------------------------------------------------------------------- entities (HTML, CSS, SQL, cross-language; design doc 17)

class EntityRef(_Model):
    """A reference made by an entity that is neither an import nor a call, as stored: the fact and the resolver's result."""
    ref_id: str
    kind: str                                      # registered kind, e.g. HTML_SCRIPT_SRC, CSS_VAR_USE, SQL_FOREIGN_KEY, JS_DOM_ID
    name: str
    qualifier: Optional[str] = None
    file_path: str
    line: Optional[int] = None
    dynamic: bool = False                          # the value is built at run time: kept, never resolved
    source_symbol: Optional[SymbolRef] = None
    resolution: str
    resolved: bool
    reason_code: Optional[str] = None
    method: Optional[str] = None
    resolver_version: Optional[int] = None
    target: Optional[EvidenceTarget] = None
    candidate_count: Optional[int] = None
    attributes: dict = {}                          # kind-specific facts of the reference (allow-listed scalar values)
    parse: ParseQuality


class EntityRefEvidence(EntityRef):
    resolved_at: Optional[datetime] = None
    candidates: list[EvidenceTarget] = []
    evidence: Optional[dict] = None                # null while PENDING


class EdgeOut(_Model):
    relationship_type: str                         # STYLES | STYLES_JSX
    source: SymbolRef
    target: SymbolRef
    resolution: str
    method: Optional[str] = None
    line: Optional[int] = None
    caveats: list[str] = []
    detail: dict = {}


class EntityDetail(SymbolBrief):
    """Any symbol, with the free-form facts of non-programming entities (an HTML element's tag, id, classes and attributes; a CSS selector's specificity
    and declarations; a SQL column's type, constraints and defaults), capped in size."""
    attributes: dict = {}
    attributes_truncated: bool = False
    signature: Optional[str] = None
    outgoing_by_status: dict[str, int] = {}        # references this entity makes, by resolution
    incoming_by_status: dict[str, int] = {}        # references that resolved to this entity, by resolution
    children_count: int = 0


class EntityRelations(_Model):
    outgoing: list[EntityRef]
    incoming: list[EntityRef]
    edges_out: list[EdgeOut]
    edges_in: list[EdgeOut]
    outgoing_truncated: bool = False
    incoming_truncated: bool = False
