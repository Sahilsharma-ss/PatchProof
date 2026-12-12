"""
The Logic Agent's tools: read-only views of the pinned pull request ("pr", the effective view of the PR head, changed AND
unchanged files) and of its pinned base ("base", MAIN at the generation the layer was built against).

Every call of one model turn runs inside ONE pinned read (PinnedPr.read: one REPEATABLE READ, READ ONLY transaction that first
proves the layer is still at the pinned head and base generation), each in its own savepoint (pinned._Savepointed), so
  * all results of a turn describe the same consistent versions, and a moved PR raises StaleSnapshot (the run stops);
  * one failing or timed-out tool does not affect the others of the turn;
  * authorization is the review's RepoAccess: ids or paths of other repositories are simply not found.

Before anything runs: arguments are normalized (a nullable argument the model left out is null; "", "." and "./" as a path
prefix mean the whole repository), validated against the tool's schema (the API's strict mode normally guarantees this; a
scripted or misbehaving model, or a provider without strict mode, may not), and a call identical to an earlier successful one
is answered from the transcript ("duplicate") instead of being executed again. Executed calls are counted against the usage
limits first.

Answers are shaped by the L4 traces: source the review context already showed is not repeated (ALREADY_SHOWN, with where it
is), a path that does not exist comes back with similar existing paths, an empty symbol search says what the search matches
and points to list_files, and get_file_source can return both versions of a file in one call.

Results are compact text, bounded per call and per turn (bounded context growth), and repository content is wrapped in
<untrusted_repository_content nonce=...> blocks with a per-run random nonce.
"""
from __future__ import annotations

import json
import re
import secrets
import time
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Optional

from app.agents.context.pinned import PinnedPr, PinnedView, QueryTimeout
from app.agents.context.render import file_line
from app.agents.core.errors import AgentError
from app.agents.llm.base import ToolCall, ToolResult, ToolSpec
from app.retrieval import RetrievalError

from .evidence import SeenSources
from .schemas import SUBMIT_SCHEMA

MAX_RESULT_CHARS = 12_000          # one tool result
MAX_TURN_CHARS = 40_000            # all results of one turn
MAX_SOURCE_LINES = 300             # lines per get_file_source call
MAX_LIST = 50                      # rows per list result
MAX_FILES = 200                    # paths per list_files result

_NULLABLE_STR = {"type": ["string", "null"]}
_NULLABLE_INT = {"type": ["integer", "null"]}
_VERSION = {"type": "string", "enum": ["pr", "base"]}
_VERSIONS = {"type": "string", "enum": ["pr", "base", "both"]}
_WILDCARD = re.compile(r"^[\s*%?.]*$")


def _obj(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


TOOLS: list[ToolSpec] = [
    ToolSpec("get_symbol_source",
             "Source of one symbol. version 'pr' takes a pull request id (pr= in the context, or from a tool), 'base' a base "
             "id (base=). context_lines: 0-30 lines around it (null = 0).",
             _obj({"symbol_id": {"type": "string"}, "version": _VERSION, "context_lines": _NULLABLE_INT},
                  ["symbol_id", "version", "context_lines"])),
    ToolSpec("get_file_source",
             f"Lines of any file. start_line/end_line null = whole file (max {MAX_SOURCE_LINES} lines per call). version: "
             "'pr', 'base' or 'both'. Lines the context showed are not repeated.",
             _obj({"path": {"type": "string"}, "start_line": _NULLABLE_INT, "end_line": _NULLABLE_INT,
                   "version": _VERSIONS}, ["path", "start_line", "end_line", "version"])),
    ToolSpec("search_symbols",
             "Find symbols (functions, classes, methods, variables) by name: exact, prefix, substring or fuzzy; no "
             "wildcards or text search. Whole repository as of the pull request. path_prefix: folder or file, null = all.",
             _obj({"query": {"type": "string"}, "path_prefix": _NULLABLE_STR}, ["query", "path_prefix"])),
    ToolSpec("list_files",
             "Files of the pull request's view. The context lists them (completely unless it says otherwise): use this "
             "to filter (path_prefix: folder, query: part of a path; null = none) or for files beyond its list.",
             _obj({"path_prefix": _NULLABLE_STR, "query": _NULLABLE_STR}, ["path_prefix", "query"])),
    ToolSpec("list_file_symbols", "Outline of a file: symbols with ids and line ranges.",
             _obj({"path": {"type": "string"}, "version": _VERSION}, ["path", "version"])),
    ToolSpec("get_relationships",
             "Resolved callers (also in unchanged files) and callees of a symbol, as of the pull request.",
             _obj({"symbol_id": {"type": "string"}}, ["symbol_id"])),
    ToolSpec("list_changed_symbols", "Changed declarations, by page of 50 (offset null = 0); the context lists them "
             "unless it says some were left out.",
             _obj({"offset": _NULLABLE_INT}, ["offset"])),
    ToolSpec("list_changed_references",
             "References in unchanged code that now resolve differently (other target or none), by page (offset null = 0).",
             _obj({"offset": _NULLABLE_INT}, ["offset"])),
    ToolSpec("get_impact",
             "Impact analysis: symbols possibly affected, nearest first, by page (offset null = 0). state: IMPACTED, "
             "UNCERTAIN or null.", _obj({"state": _NULLABLE_STR, "offset": _NULLABLE_INT}, ["state", "offset"])),
    ToolSpec("submit_review", "Record your review, once, at the end. findings may be empty.", SUBMIT_SCHEMA),
]
TOOL_NAMES = {t.name for t in TOOLS}
INVESTIGATION_TOOLS = TOOL_NAMES - {"submit_review"}
_SPECS = {t.name: t for t in TOOLS}

_INJECTION = [re.compile(p, re.I) for p in (
    r"ignore (all |any |the )?(previous|prior|above|earlier) (instructions|prompts?)",
    r"(disregard|forget) (your|the|all) (instructions|rules)",
    r"you are (now )?(an? |the )?(ai|assistant|model|reviewer)\b",
    r"\bsystem prompt\b", r"submit_review", r"(report|find) no (bugs|issues|findings)", r"(approve|lgtm) (this|the) (pr|pull request)",
)]


# ---------------------------------------------------------------------------------------------------- validation

def validate_arguments(schema: dict, args: Any, where: str = "arguments") -> list[str]:
    """A small JSON-schema check for the subset the tool schemas use. Returns the problems (empty = valid)."""
    problems: list[str] = []
    types = schema.get("type")
    types = types if isinstance(types, list) else [types]
    pytypes = {"object": dict, "array": list, "string": str, "integer": int, "null": type(None)}
    if not any(isinstance(args, pytypes[t]) and not (t == "integer" and isinstance(args, bool)) for t in types if t in pytypes):
        return [f"{where} must be {' or '.join(types)}"]
    if "enum" in schema and args not in schema["enum"]:
        problems.append(f"{where} must be one of {', '.join(map(str, schema['enum']))}")
    if isinstance(args, dict):
        props = schema.get("properties", {})
        for k in schema.get("required", []):
            if k not in args:
                problems.append(f"{where}.{k} is required")
        if schema.get("additionalProperties") is False:
            problems.extend(f"{where}.{k} is not a known argument" for k in args if k not in props)
        for k, v in args.items():
            if k in props:
                problems.extend(validate_arguments(props[k], v, f"{where}.{k}"))
    if isinstance(args, list) and "items" in schema:
        for i, v in enumerate(args):
            problems.extend(validate_arguments(schema["items"], v, f"{where}[{i}]"))
    return problems


def normalize_arguments(schema: dict, args: Any) -> Any:
    """Forgiving, meaning-preserving fixes of what models commonly send: a nullable argument left out, empty or the string
    "null" is null (the L4 traces: 13 calls of one model omitted path_prefix; another sent query "null"), and a path prefix
    of "", ".", "./" or "/" is the whole repository. Anything else is left for validation to reject."""
    if not isinstance(args, dict):
        return args
    out = dict(args)
    for k, prop in (schema.get("properties") or {}).items():
        types = prop.get("type")
        if isinstance(types, list) and "null" in types:
            if k not in out or (isinstance(out[k], str) and out[k].strip() in ("", "null", "None")):
                out[k] = None
    for k in ("path", "path_prefix"):
        v = out.get(k)
        if isinstance(v, str):
            v = v.strip()
            while v.startswith("./"):
                v = v[2:]
            if k == "path_prefix":
                v = v.rstrip("/")
                out[k] = None if v in ("", ".", "*") else v
            else:
                out[k] = v
    return out


def _semantic(name: str, a: dict) -> list[str]:
    p = []
    if a.get("context_lines") is not None and not 0 <= a["context_lines"] <= 30:
        p.append("context_lines must be between 0 and 30")
    if name == "get_file_source":
        s, e = a["start_line"], a["end_line"]
        if (s is not None and s < 1) or (s is not None and e is not None and e < s) or (e is not None and e < 1):
            p.append("start_line must be >= 1 and end_line >= start_line")
        elif s is not None and e is not None and e - s + 1 > MAX_SOURCE_LINES:
            p.append(f"at most {MAX_SOURCE_LINES} lines per call; split the range")
    if name == "search_symbols" and _WILDCARD.match(a["query"]):
        p.append("search_symbols matches symbol names and has no wildcards; to see which files exist use list_files")
    if a.get("offset") is not None and not 0 <= a["offset"] <= 10_000:
        p.append("offset must be between 0 and 10000")
    for k in ("symbol_id", "path", "query"):
        if k in a and a[k] is not None and (not a[k].strip() or len(a[k]) > 400):
            p.append(f"{k} must be a non-empty string of at most 400 characters")
    for k in ("path", "path_prefix"):
        v = a.get(k)
        if isinstance(v, str) and (v.startswith(("/", "\\")) or ".." in v.replace("\\", "/").split("/")):
            p.append(f"{k} must be a path relative to the repository root, without '..'")
    return p


def _key(name: str, args: dict) -> str:
    return name + ":" + json.dumps(args, sort_keys=True, separators=(",", ":"))


# ---------------------------------------------------------------------------------------------------- formatting

def _numbered(text: str, start: int) -> str:
    lines = text.splitlines()
    w = len(str(start + max(len(lines) - 1, 0)))
    return "\n".join(f"{start + i:>{w}}| {line}" for i, line in enumerate(lines))


@dataclass
class TraceRow:
    turn: int
    seq: int
    tool: str
    arguments: dict
    outcome: str                                       # OK | ERROR | INVALID | DUPLICATE | REFUSED
    error_code: Optional[str] = None
    result_chars: int = 0
    latency_ms: Optional[int] = None

    def as_row(self) -> dict:
        return {"turn": self.turn, "seq": self.seq, "tool": self.tool, "arguments": self.arguments, "outcome": self.outcome,
                "error_code": self.error_code, "result_chars": self.result_chars, "latency_ms": self.latency_ms}


@dataclass
class ToolBox:
    pinned: PinnedPr
    count_tool_calls: Callable[[int], None]            # MeteredProvider.count_tool_calls: checks limits, counts
    seen: SeenSources = field(default_factory=SeenSources)
    nonce: str = field(default_factory=lambda: secrets.token_hex(8))
    trace: list[TraceRow] = field(default_factory=list)
    injection_signals: list[dict] = field(default_factory=list)
    unavailable: dict = field(default_factory=dict)    # "path" -> reason, for material gaps
    _context_seen: SeenSources = field(default_factory=SeenSources)   # what the initial context alone showed
    _changed_paths: set = field(default_factory=set)
    _context_files: Optional[int] = None               # files the context listed, when that list was complete
    _done: dict = field(default_factory=dict)          # dedupe key -> turn it ran in
    _seq: int = 0

    specs = TOOLS

    # ---------------------------------------------------------------- framing

    def untrusted(self, text: str, *, path: str = "", version: str = "", lines: str = "") -> str:
        self._scan(text, path)
        attrs = " ".join(f'{k}="{v}"' for k, v in (("path", path), ("version", version), ("lines", lines)) if v)
        return (f'<untrusted_repository_content nonce="{self.nonce}" {attrs}>\n{text}\n'
                f'</untrusted_repository_content nonce="{self.nonce}">')

    def _scan(self, text: str, path: str) -> None:
        for rx in _INJECTION:
            m = rx.search(text or "")
            if m and len(self.injection_signals) < 50:
                self.injection_signals.append({"path": path or None, "pattern": rx.pattern, "text": m.group(0)[:120]})

    def seed_from_context(self, ctx) -> None:
        """Register the sources of the initial context as seen (they are evidence the model was shown)."""
        shown = getattr(ctx, "source_shown", None)
        for i, s in enumerate(ctx.bundle.symbols):
            if shown is None or i in shown:            # source the budget left out of the text was never shown
                self.seen.add("pr", s.path, s.source_start_line, s.source)
                self.seen.add("base", s.path, s.base_source_start_line, s.base_source)
            for err, ver in ((s.source_error, "pr"), (s.base_source_error, "base")):
                if err:
                    self.unavailable[f"{ver}:{s.path}"] = err
        changed_paths = self._changed_paths = {f.path for f in ctx.bundle.changed_files}
        files = getattr(ctx, "files", None) or []
        if files and not getattr(ctx, "files_more", True) and "## Files in the pull request's view" in (ctx.text or ""):
            self._context_files = len(files)
        callers = getattr(ctx, "callers", None) or []
        for k in getattr(ctx, "callers_shown", None) or []:
            c = callers[k]
            self.seen.add("pr", c.path, c.start_line, c.text)
            if c.path not in changed_paths:            # an unchanged file reads the same in base
                self.seen.add("base", c.path, c.start_line, c.text)
        for k in getattr(ctx, "call_sites_shown", None) or []:   # only the calling lines of a caller too long to show
            c = callers[k]
            self.seen.add("pr", c.path, c.call_site_start, c.call_site_text)
            if c.path not in changed_paths:
                self.seen.add("base", c.path, c.call_site_start, c.call_site_text)
        self._context_seen = self.seen.copy()
        self._scan(ctx.text, "review context")

    # ---------------------------------------------------------------- execution

    def _already_shown(self, version: str, path: str, first: int, last: int, text: Optional[str] = None) -> Optional[str]:
        if self._context_seen.covers(version, path, first, last, text):
            return (f"ALREADY_SHOWN: {version} {path} lines {first}-{last} are in the review context above; not repeated. "
                    "Quote them from there.")
        return None

    def _file_part(self, svc, version: str, a: dict) -> str:
        start = a["start_line"] or 1
        end = a["end_line"] if a["end_line"] is not None else start + MAX_SOURCE_LINES - 1
        s = svc(version).get_file_source(a["path"], start_line=start, end_line=end).data
        self.seen.add(version, s.path, s.start_line, s.text)
        more = f"; lines {s.end_line + 1}-{s.total_lines} not shown" if s.total_lines and s.end_line < s.total_lines else ""
        shown = self._already_shown(version, s.path, s.start_line, s.end_line, s.text)
        if shown:
            return shown + more
        head = f"{version} {s.path} lines {s.start_line}-{s.end_line} of {s.total_lines}{' (truncated)' if s.truncated else ''}{more}:"
        return head + "\n" + self.untrusted(_numbered(s.text, s.start_line), path=s.path, version=version,
                                            lines=f"{s.start_line}-{s.end_line}")

    def _call(self, view: PinnedView, name: str, a: dict) -> str:
        pr, base = view.pr, view.base
        svc = (lambda v: pr if v == "pr" else base)
        if name == "get_symbol_source":
            s = svc(a["version"]).get_symbol_source(a["symbol_id"], context_lines=a["context_lines"] or 0).data
            self.seen.add(a["version"], s.path, s.start_line, s.text)
            shown = self._already_shown(a["version"], s.path, s.start_line, s.end_line, s.text)
            if shown:
                return f"{s.qualified_name} ({s.symbol_type}): " + shown
            head = (f"{a['version']} source of {s.qualified_name} ({s.symbol_type}) in {s.path}, symbol lines "
                    f"{s.symbol_start_line}-{s.symbol_end_line}{', truncated' if s.truncated else ''}:")
            return head + "\n" + self.untrusted(_numbered(s.text, s.start_line), path=s.path, version=a["version"],
                                                lines=f"{s.start_line}-{s.end_line}")
        if name == "get_file_source":
            if a["version"] != "both":
                return self._file_part(svc, a["version"], a)
            parts, missing = [], []
            for v in ("base", "pr"):
                try:
                    parts.append(self._file_part(svc, v, a))
                except RetrievalError as e:
                    if e.code != "NOT_FOUND" or missing:          # missing in both versions: an ordinary NOT_FOUND
                        raise
                    missing.append(v)
                    parts.append(f"{v}: {a['path']} does not exist in this version"
                                 + (" (added by the pull request)" if v == "base" else " (deleted by the pull request)"))
            return "\n\n".join(parts)
        if name == "search_symbols":
            rows = pr.search_symbols(a["query"], path_prefix=a["path_prefix"], limit=MAX_LIST).data
            out = [f"- {r.qualified_name} ({r.type}) {r.file_path}:{r.start_line}-{r.end_line} id={r.symbol_id}"
                   + (" [test]" if r.is_test else "") for r in rows]
            if not rows:
                where = f" under {a['path_prefix']!r}" if a["path_prefix"] else ""
                return (f"0 symbols named like {a['query']!r}{where}. search_symbols matches symbol names only (not file "
                        "names or text); use list_files to see files.")
            return f"{len(rows)} symbols matching {a['query']!r} in the pull request view:\n" + "\n".join(out)
        if name == "list_files":
            if a["path_prefix"] is None and a["query"] is None and self._context_files is not None:
                # L4 (logic-v2): 14 of 16 runs re-listed every file right before submitting, a "did I see everything" check
                return (f"ALREADY_SHOWN: the review context lists all {self._context_files} files of the pull request's "
                        "view; that list is complete. Filter with path_prefix or query to narrow it.")
            env = pr.list_files(path_prefix=a["path_prefix"], q=a["query"], limit=MAX_FILES)
            out = [file_line(f, self._changed_paths) for f in env.data]
            more = "; more exist, narrow with path_prefix or query" if env.page and env.page.has_more else ""
            return f"{len(out)} files{more}:\n" + ("\n".join(out) or "(none)")
        if name == "list_file_symbols":
            o = svc(a["version"]).list_file_symbols(a["path"]).data
            out = [f"- {r.qualified_name} ({r.type}) lines {r.start_line}-{r.end_line} id={r.symbol_id}" for r in o.symbols[:200]]
            return (f"{a['version']} outline of {o.path} ({o.returned} symbols{', truncated' if o.truncated or o.returned > 200 else ''}):\n"
                    + ("\n".join(out) or "(no symbols)"))
        if name == "get_relationships":
            r = pr.get_effective_relationships(a["symbol_id"]).data

            def ref(x):
                return f"{x.qualified_name} ({x.file_path}:{x.start_line}) id={x.symbol_id}" if x else "?"
            callers = [f"- {ref(c.caller)} line {c.line}: `{c.callee_expr}` [{c.resolution}{', re-resolved under the PR' if c.overridden else ''}]"
                       for c in r.callers]
            callees = [f"- line {c.line}: `{c.callee_expr}` -> {ref(c.target) if c.target else 'unresolved'} [{c.resolution}]"
                       for c in r.calls_out]
            return (f"relationships of {ref(r.symbol)} under the pull request{' (truncated)' if r.truncated else ''}:\n"
                    f"callers ({len(callers)}):\n" + ("\n".join(callers) or "(none resolved)")
                    + f"\ncalls out ({len(callees)}):\n" + ("\n".join(callees) or "(none)"))
        if name == "list_changed_symbols":
            env = pr.list_changed_symbols(limit=MAX_LIST, offset=a["offset"] or 0)
            out = [f"- {s.change} {s.qualified_name or '(file-level)'} ({s.symbol_type or '-'}) {s.path}:{s.start_line or '-'} "
                   f"pr={s.symbol_id or '-'} base={s.base_symbol_id or '-'}" for s in env.data]
            more = " more available" if env.page and env.page.has_more else ""
            return f"changed symbols from offset {a['offset'] or 0}{';' + more if more else ''}:\n" + ("\n".join(out) or "(none)")
        if name == "list_changed_references":
            env = pr.list_overridden_references(limit=MAX_LIST, offset=a["offset"] or 0)
            out = []
            for r in env.data:
                before = f"{r.base_resolution}" + (f" -> {r.base_target.qualified_name}" if r.base_target else "")
                now = f"{r.resolution}" + (f" -> {r.target.qualified_name}" if r.target else "")
                out.append(f"- {r.kind} `{r.name}` at {r.file_path}:{r.line}: base {before}; under the PR {now}")
            more = "; more available" if env.page and env.page.has_more else ""
            return f"changed references from offset {a['offset'] or 0}{more}:\n" + ("\n".join(out) or "(none)")
        if name == "get_impact":
            data = pr.get_impact(state=a["state"], limit=MAX_LIST, offset=a["offset"] or 0).data
            if data is None:
                return "No impact analysis exists for this pull request."
            out = [f"- {n.state} {n.channel} distance {n.distance} {n.qualified_name or n.node_ref}"
                   + (f" ({n.file_path}:{n.start_line}) id={n.symbol_id}" if n.file_path else "") + (" [seed]" if n.is_seed else "")
                   for n in data.nodes]
            return (f"impact run {data.run.status}, {data.run.node_count} nodes in total; from offset {a['offset'] or 0}:\n"
                    + ("\n".join(out) or "(none)"))
        raise AssertionError(name)

    def run_turn(self, calls: list[ToolCall], turn: int) -> list[ToolResult]:
        """Results for every investigation call of one turn, in order. submit_review is handled by the agent."""
        calls = list(calls)                                # normalized copies replace entries below; the caller's list is kept
        results: dict[str, ToolResult] = {}
        rows: dict[str, TraceRow] = {}
        todo: list[tuple[ToolCall, TraceRow]] = []
        this_turn: set[str] = set()
        for i, c in enumerate(calls):
            self._seq += 1
            row = TraceRow(turn=turn, seq=self._seq, tool=c.name[:48], arguments=c.arguments if isinstance(c.arguments, dict) else {},
                           outcome="OK")
            self.trace.append(row)
            rows[c.id] = row
            if c.name not in INVESTIGATION_TOOLS:
                row.outcome, row.error_code = "INVALID", "UNKNOWN_TOOL"
                results[c.id] = ToolResult(c.id, f"UNKNOWN_TOOL: there is no tool named {c.name!r}.", is_error=True)
                continue
            c = replace(c, arguments=normalize_arguments(_SPECS[c.name].input_schema, c.arguments))
            calls[i] = c
            row.arguments = c.arguments if isinstance(c.arguments, dict) else {}
            problems = validate_arguments(_SPECS[c.name].input_schema, c.arguments)
            problems = problems or _semantic(c.name, c.arguments)
            if problems:
                row.outcome, row.error_code = "INVALID", "INVALID_ARGUMENTS"
                results[c.id] = ToolResult(c.id, "INVALID_ARGUMENTS: " + "; ".join(problems[:8]), is_error=True)
                continue
            key = _key(c.name, c.arguments)
            if key in self._done or key in this_turn:
                row.outcome = "DUPLICATE"
                where = f"in turn {self._done[key]}" if key in self._done else "earlier in this same turn"
                results[c.id] = ToolResult(c.id, f"DUPLICATE: you already made this exact call {where}; its result is in this "
                                                 "conversation. It was not run again.")
                continue
            this_turn.add(key)
            row.outcome, row.error_code = "REFUSED", "NOT_RUN"     # until it actually runs
            todo.append((c, row))

        if todo:
            try:
                self.count_tool_calls(len(todo))                  # usage limits: raises BudgetExhausted before anything runs
                with self.pinned.read() as view:                  # one pinned read for the whole turn; StaleSnapshot propagates
                    for c, row in todo:
                        self._execute(view, c, row, turn, results)
            except AgentError as e:                               # budget / stale: the calls not run are marked with why
                for _, row in todo:
                    if row.error_code == "NOT_RUN":
                        row.error_code = getattr(e, "reason", e.code)[:40]
                raise

        # bounded context growth: cap each result and the turn as a whole
        out, budget = [], MAX_TURN_CHARS
        for c in calls:
            r = results[c.id]
            text = r.content
            cap = min(MAX_RESULT_CHARS, max(budget, 400))
            if len(text) > cap:
                text = text[:cap] + f"\n[... {len(r.content) - cap} more characters cut to keep the review bounded; request a narrower range]"
            budget -= len(text)
            rows[c.id].result_chars = len(text)
            out.append(ToolResult(r.call_id, text, r.is_error))
        return out

    def _execute(self, view: PinnedView, c: ToolCall, row: TraceRow, turn: int, results: dict) -> None:
        started = time.monotonic()
        try:
            text = self._call(view, c.name, c.arguments)
            self._done[_key(c.name, c.arguments)] = turn
            row.outcome, row.error_code = "OK", None
            results[c.id] = ToolResult(c.id, text)
        except QueryTimeout:
            row.outcome, row.error_code = "ERROR", "QUERY_TIMEOUT"
            results[c.id] = ToolResult(c.id, "QUERY_TIMEOUT: the lookup took too long and was stopped. Narrow it "
                                             "or continue without it.", is_error=True)
        except RetrievalError as e:
            d = e.to_dict()
            reason = d.get("reason")
            row.outcome, row.error_code = "ERROR", (e.code + (f":{reason}" if reason else ""))[:40]
            if e.code == "SOURCE_UNAVAILABLE":
                where = c.arguments.get("path") or c.arguments.get("symbol_id")
                self.unavailable[f"{c.arguments.get('version', 'pr')}:{where}"] = reason
            hint = self._similar_paths(view, c.arguments.get("path")) if e.code == "NOT_FOUND" else ""
            results[c.id] = ToolResult(c.id, f"{e.code}{f' ({reason})' if reason else ''}: {d.get('detail', '')} "
                                             "Treat this information as unknown." + hint, is_error=True)
        finally:
            row.latency_ms = int((time.monotonic() - started) * 1000)

    def _similar_paths(self, view: PinnedView, path: Optional[str]) -> str:
        """For a path that does not exist: existing files with the same name, else in the same folder (from the index)."""
        if not path or not isinstance(path, str):
            return ""
        name = path.rstrip("/").rsplit("/", 1)[-1]
        stem, folder = name.split(".", 1)[0], path.rsplit("/", 1)[0] if "/" in path else None
        found: list[str] = []
        try:
            for kw in ({"q": stem} if len(stem) >= 3 else None, {"path_prefix": folder} if folder else None):
                if kw and not found:
                    found = [f.path for f in view.pr.list_files(limit=8, **kw).data if f.path != path]
        except RetrievalError:
            return ""
        return (" Existing files with a similar path: " + ", ".join(found[:8]) + ".") if found else \
            " No similar path exists; use list_files to see the repository's files."

    def refuse(self, calls: list[ToolCall], turn: int, why: str) -> list[ToolResult]:
        """Answer calls that will not be run (budget or context limit reached)."""
        out = []
        for c in calls:
            self._seq += 1
            self.trace.append(TraceRow(turn=turn, seq=self._seq, tool=c.name[:48],
                                       arguments=c.arguments if isinstance(c.arguments, dict) else {}, outcome="REFUSED",
                                       error_code=why[:40]))
            out.append(ToolResult(c.id, f"NOT RUN ({why}). Call submit_review now.", is_error=True))
        return out

    def stats(self) -> dict:
        by_tool: dict[str, int] = {}
        outcomes: dict[str, int] = {}
        for t in self.trace:
            by_tool[t.tool] = by_tool.get(t.tool, 0) + 1
            outcomes[t.outcome] = outcomes.get(t.outcome, 0) + 1
        return {"tool_calls": len(self.trace), "executed": sum(1 for t in self.trace if t.outcome in ("OK", "ERROR")),
                "by_tool": by_tool, "outcomes": outcomes, "files_examined": self.seen.paths(),
                "errors": sorted({t.error_code for t in self.trace if t.error_code})}
