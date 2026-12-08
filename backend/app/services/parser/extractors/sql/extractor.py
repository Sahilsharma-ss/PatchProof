"""
SQL extractor (design doc 17, section 6). Handles `.sql` files in the standard, MySQL and PostgreSQL dialects.

  1. choose the dialect (dialects.py) and split the file into statements with locations (splitter.py)
  2. parse each statement with sqlglot (per dialect); a statement it returns as an opaque command is read from its tokens (opaque.py)
  3. emit entities (ddl.py, dml.py) and references; group statements into transactions; attach migration metadata (migrations.py)

Nothing is ever executed against a database: the extractor reads text. A statement that cannot be understood is kept as an `unparsed` SQL_STATEMENT with
the reason, and the file is stored PARTIAL with the lines of those statements; nothing is guessed to fill the gap.

File attributes: dialect, dialect_source (directive | option | path | content | default), dialect_features, statement_count, parsed_count, unparsed_count,
migration {tool, version, order_key, name, direction, repeatable} (when the path or markers say it is one), delimiter_directives, down_section_offset.
Large data statements: an INSERT longer than MAX_INSERT_CHARS is parsed up to its first value tuple (`rows_truncated`), a file keeps at most DML_LIMIT
data-statement entities (`dml_truncated`).
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

import sqlglot
from sqlglot import exp
from sqlglot.tokens import TokenType

from app.services.parser.extractors.base_extractor import BaseExtractor
from app.services.parser.extractors.web_common import clip
from app.services.parser.models.parser_models import FileInfo

from . import dialects, migrations
from .builder import Ctx, ident_of, qname
from .ddl import handle_alter, handle_create, handle_drop
from .dml import Analyzer, statement_attributes
from .opaque import handle_opaque
from .splitter import Statement, split_with_delimiters, tokenize

logging.getLogger("sqlglot").setLevel(logging.CRITICAL)

MAX_INSERT_CHARS = 20_000
DML_LIMIT = 5_000
_TX_BEGIN = {"BEGIN", "START"}
_DML_TYPES = (exp.Select, exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Union, exp.Subquery)


class SqlExtractor(BaseExtractor):
    language = "sql"
    extensions = (".sql",)

    def __init__(self, repo_root=None, max_file_bytes: int = 5_000_000, raise_on_error: bool = False, dialect: Optional[str] = None) -> None:
        super().__init__(repo_root, max_file_bytes, raise_on_error)
        self.dialect_option = dialect

    def extract_source(self, source: str, file_path: str | Path = "<string>", encoding: str = "utf-8") -> FileInfo:
        path = Path(file_path)
        info = self._new_file_info(path, source, encoding)
        try:
            self._run(info, source)
        except Exception as exc:                                    # an extractor bug must not stop a scan
            if self.raise_on_error:
                raise
            return self._failure(path, f"{type(exc).__name__}: {exc}")
        return info

    # ------------------------------------------------------------------
    def _run(self, info: FileInfo, source: str) -> None:
        rel = info.relative_path
        try:
            probe = tokenize(source, dialects.STANDARD)
        except Exception:                                           # noqa: BLE001
            probe = []
        choice = dialects.choose(rel, source, self.dialect_option, probe)
        statements, directives = split_with_delimiters(source, choice.dialect)
        mig = migrations.classify(rel)
        down_at = migrations.down_marker_offset(source)
        if mig is None and (down_at is not None or migrations.has_up_marker(source)):
            mig = dict(tool="marker", version=None, order_key=[2, 0], name=Path(rel).stem, direction="both")
        x = Ctx(source, rel, info, choice)
        bad: list[tuple[int, str]] = []
        kinds: list[tuple[int, str]] = []
        parsed = 0
        for st in statements:
            ok, kind = self._statement(x, st)
            kinds.append((st.index, kind))
            if ok:
                parsed += 1
            else:
                bad.append((x.pos(st.start)[0], st.error or "unparsed"))
        self._transactions(x, statements, kinds)
        if down_at is not None:
            for s in x.top:
                if x.starts[s.start_line - 1] >= down_at:
                    s.attributes["migration_section"] = "down"
        info.symbols = x.top
        at = info.attributes
        at.update({k: v for k, v in dict(
            dialect=choice.dialect, dialect_source=choice.source, dialect_features=choice.features or None, statement_count=len(statements),
            parsed_count=parsed, unparsed_count=len(bad) or None, migration=mig, delimiter_directives=directives or None,
            down_section_offset=down_at).items() if v is not None})
        if bad:
            lines = ", ".join(str(l) for l, _ in bad[:10])
            info.parse_error = (f"{len(bad)} of {len(statements)} statement(s) could not be understood (line(s) {lines}"
                                f"{' ...' if len(bad) > 10 else ''}); they are kept as unparsed statements")

    # ------------------------------------------------------------------
    def _parse(self, x: Ctx, st: Statement) -> tuple[Optional[exp.Expression], Optional[str]]:
        text = st.text
        if len(text) > MAX_INSERT_CHARS and text.lstrip()[:6].upper() in ("INSERT", "REPLAC"):
            text = self._head_of_insert(st) or text
        elif text.lstrip()[:7].upper() == "REPLACE":
            return None, None
        try:
            return sqlglot.parse_one(text, read=x.sg or None), None
        except Exception as exc:                                    # noqa: BLE001
            return None, clip(str(exc).splitlines()[0] if str(exc) else type(exc).__name__, 160)

    @staticmethod
    def _head_of_insert(st: Statement) -> Optional[str]:
        """An INSERT up to the end of its first value tuple (the remaining rows say nothing about structure)."""
        toks = st.tokens
        for i, t in enumerate(toks):
            if t.text.upper() in ("VALUES", "VALUE") and i + 1 < len(toks) and toks[i + 1].token_type == TokenType.L_PAREN:
                depth = 0
                for j in range(i + 1, len(toks)):
                    if toks[j].token_type == TokenType.L_PAREN:
                        depth += 1
                    elif toks[j].token_type == TokenType.R_PAREN:
                        depth -= 1
                        if depth == 0:
                            return st.text[: toks[j].end + 1 - st.start]
        return None

    def _statement(self, x: Ctx, st: Statement) -> tuple[bool, str]:
        """(understood, kind). Emits entities."""
        if st.error:
            x.entity("SQL_STATEMENT", "unparsed", st, None, "unparsed", {"kind": "unparsed", "reason": st.error, "dialect": x.d, "text": clip(" ".join(st.text.split()), 200)})
            return False, "unparsed"
        e, err = self._parse(x, st)
        first = st.tokens[0].text.upper() if st.tokens else ""
        if e is None and err is None:                               # REPLACE INTO etc.: tokens only
            e = None
        if e is not None and not isinstance(e, exp.Command):
            kind = self._dispatch(x, st, e)
            if kind:
                return True, kind
        if handle_opaque(x, st, e):
            return True, "opaque"
        if e is not None and isinstance(e, exp.Command):
            reason = f"not supported by the {x.d} parser: {clip(first, 30)}"
        elif e is not None:
            reason = "statement kind not modelled"
            # a parsed statement we do not model is still a located, named statement
            x.entity("SQL_STATEMENT", clip(" ".join(st.text.split()), 80), st, None, "other",
                     {"kind": type(e).__name__.lower(), "dialect": x.d, "text": clip(" ".join(st.text.split()), 200)})
            return True, "other"
        else:
            reason = err or "parse error"
        x.entity("SQL_STATEMENT", clip(" ".join(st.text.split()), 80), st, None, "unparsed",
                 {"kind": "unparsed", "reason": reason, "dialect": x.d, "text": clip(" ".join(st.text.split()), 200)})
        return False, "unparsed"

    def _dispatch(self, x: Ctx, st: Statement, e: exp.Expression) -> Optional[str]:
        if isinstance(e, exp.Create):
            return "create" if handle_create(x, st, e) else None
        if isinstance(e, exp.Alter):
            return "alter" if handle_alter(x, st, e) else None
        if isinstance(e, exp.Drop):
            return "drop" if handle_drop(x, st, e) else None
        if isinstance(e, _DML_TYPES) or isinstance(e, exp.TruncateTable):
            if x.dml_budget <= 0:
                x.info.attributes["dml_truncated"] = True
                return "dml"
            x.dml_budget -= 1
            sym = x.entity("SQL_STATEMENT", clip(" ".join(st.text.split()), 80), st, None, "dml", {"dialect": x.d})
            a = Analyzer(x, st, sym)
            kind = a.statement(e)
            sym.attributes.update(statement_attributes(a, e, kind))
            if len(st.text) > MAX_INSERT_CHARS:
                sym.attributes["rows_truncated"] = True
            sym.name = clip(f"{kind.upper()} {a.tables[0]['name'] if a.tables else ''}".strip(), 255)
            return kind
        if isinstance(e, exp.Comment):
            target = e.this
            sym = x.entity("SQL_STATEMENT", "COMMENT", st, None, "comment", {"kind": "comment", "object": str(e.args.get("kind") or "").lower(), "dialect": x.d})
            if isinstance(target, exp.Table):
                x.table_ref(st, target, sym, "comment")
            elif isinstance(target, exp.Column):
                tname, _ = ident_of(target.args.get("table"))
                x.ref("SQL_COLUMN_REF", target.name, st, target.args.get("this"), sym, qualifier="comment", table=tname,
                      schema=ident_of(target.args.get("db"))[0], bound="qualified")
            return "comment"
        if isinstance(e, exp.Use):
            nm = ident_of(e.this)[0]
            x.entity("SQL_STATEMENT", f"USE {nm}", st, None, "use", {"kind": "use_database", "database": nm, "dialect": x.d})
            return "use"
        if isinstance(e, (exp.Transaction, exp.Commit, exp.Rollback)) or (isinstance(e, exp.Alias) and st.tokens and st.tokens[0].text.upper() == "START"):
            op = "begin" if isinstance(e, (exp.Transaction, exp.Alias)) else "commit" if isinstance(e, exp.Commit) else "rollback"
            x.entity("SQL_STATEMENT", op.upper(), st, None, "tx", {"kind": "transaction", "op": op, "dialect": x.d})
            return "transaction"
        if isinstance(e, exp.Grant) or type(e).__name__ in ("Revoke",):
            x.entity("SQL_STATEMENT", type(e).__name__.upper(), st, None, "grant", {"kind": type(e).__name__.lower(), "dialect": x.d})
            return "grant"
        if isinstance(e, exp.Set):
            x.entity("SQL_STATEMENT", "SET", st, None, "set", {"kind": "set", "dialect": x.d, "text": clip(" ".join(st.text.split()), 160)})
            return "set"
        return None

    # ------------------------------------------------------------------
    def _transactions(self, x: Ctx, statements: list[Statement], kinds: list[tuple[int, str]]) -> None:
        """Mark each top-level entity with its transaction (id and outcome); statements of a ROLLBACK'd transaction do not take effect."""
        by_index: dict[int, list] = {}
        for s in x.top:
            by_index.setdefault(s.attributes.get("stmt_index", -1), []).append(s)
        tx_id, open_start = 0, None
        members: list[int] = []
        for idx, kind in kinds:
            syms = by_index.get(idx, [])
            op = next((s.attributes.get("op") for s in syms if s.attributes.get("kind") == "transaction"), None)
            if op == "begin" and open_start is None:
                tx_id += 1
                open_start, members = idx, [idx]
            elif op in ("commit", "rollback") and open_start is not None:
                members.append(idx)
                outcome = "committed" if op == "commit" else "rolled_back"
                for m in members:
                    for s in by_index.get(m, []):
                        s.attributes["tx_id"], s.attributes["tx_outcome"] = tx_id, outcome
                open_start, members = None, []
            elif open_start is not None:
                members.append(idx)
        if open_start is not None:
            for m in members:
                for s in by_index.get(m, []):
                    s.attributes["tx_id"], s.attributes["tx_outcome"] = tx_id, "unterminated"
