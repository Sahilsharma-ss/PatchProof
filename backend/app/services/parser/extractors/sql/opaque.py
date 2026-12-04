"""
Constructs the parser library returns as an opaque command or fails on, read from its TOKENS (never from regular expressions over raw text):

  PostgreSQL   CREATE POLICY / DROP POLICY, ALTER TABLE ... ROW LEVEL SECURITY, CREATE SCHEMA / EXTENSION / DOMAIN, SET search_path, DO blocks,
               plpgsql function bodies (header and body statements), SAVEPOINT / RELEASE
  MySQL        CREATE PROCEDURE (BEGIN ... END), CREATE TRIGGER with a single-statement or BEGIN body, RENAME TABLE, REPLACE INTO, LOCK TABLES

Routine and trigger BODIES are analysed statement by statement: control flow (IF/ELSE/LOOP/FOR ... LOOP) is skipped to the data statement it guards,
`PERFORM` is read as SELECT, `x := (SELECT ...)` as the SELECT, variables and parameters are not reported as columns, and dynamic SQL
(`EXECUTE format(...)`, `PREPARE`) is counted as `dynamic_sql` and never parsed. A body piece that cannot be parsed is counted in `body_unparsed`; nothing is guessed.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

import sqlglot
from sqlglot import exp
from sqlglot.tokens import Token, TokenType

from app.services.parser.extractors.web_common import clip
from app.services.parser.models.parser_models import SymbolInfo

from .builder import Ctx
from .dialects import fold
from .dml import Analyzer, Scope, Source, statement_attributes
from .splitter import Statement, split_tokens, tokenize

logging.getLogger("sqlglot").setLevel(logging.CRITICAL)

_DML = {"SELECT", "INSERT", "UPDATE", "DELETE", "WITH", "MERGE", "REPLACE", "TRUNCATE"}
_SKIP_HEAD = {"IF", "ELSIF", "ELSEIF", "ELSE", "THEN", "WHEN", "LOOP", "BEGIN", "DECLARE", "FOR", "WHILE", "CASE", "REPEAT", "END", "EXCEPTION",
              "RETURN", "QUERY", "PERFORM", "DO", "OPEN", "FETCH", "IN", "NOT", "AND", "OR", "NULL", "EXISTS"}


class Toks:
    """A small cursor over a statement's tokens."""

    def __init__(self, tokens: list[Token], source: str):
        self.t = [k for k in tokens if k.token_type != TokenType.COMMENT]
        self.i = 0
        self.source = source
        self.or_replace = False

    def peek(self, n: int = 0) -> Optional[Token]:
        j = self.i + n
        return self.t[j] if j < len(self.t) else None

    def up(self, n: int = 0) -> str:
        k = self.peek(n)
        return k.text.upper() if k is not None and k.token_type not in (TokenType.STRING,) else ""

    def eat(self, *words: str) -> bool:
        if all(self.up(i) == w for i, w in enumerate(words)):
            self.i += len(words)
            return True
        return False

    def name(self) -> Optional[tuple[str, Optional[str], Token]]:
        """`a`, `s.a`, `"S"."a"` -> (name, schema, token of name)."""
        k = self.peek()
        if k is None or k.token_type in (TokenType.L_PAREN, TokenType.SEMICOLON, TokenType.COMMA):
            return None
        parts = [k]
        self.i += 1
        while self.peek() is not None and self.peek().text == "." and self.peek(1) is not None:
            self.i += 1
            parts.append(self.peek())
            self.i += 1
        last = parts[-1]
        schema = parts[-2].text if len(parts) > 1 else None
        return last.text, schema, last

    def group(self) -> list[Token]:
        """The tokens inside a balanced parenthesis group starting at the cursor (cursor ends after the ')')."""
        if self.peek() is None or self.peek().token_type != TokenType.L_PAREN:
            return []
        depth, out = 0, []
        while self.peek() is not None:
            k = self.peek()
            self.i += 1
            if k.token_type == TokenType.L_PAREN:
                depth += 1
                if depth == 1:
                    continue
            elif k.token_type == TokenType.R_PAREN:
                depth -= 1
                if depth == 0:
                    break
            out.append(k)
        return out

    def rest(self) -> list[Token]:
        out = self.t[self.i:]
        self.i = len(self.t)
        return out


def _text(source: str, toks: list[Token]) -> str:
    return source[toks[0].start: toks[-1].end + 1] if toks else ""


def _split_commas(toks: list[Token]) -> list[list[Token]]:
    out, cur, depth = [], [], 0
    for k in toks:
        if k.token_type == TokenType.L_PAREN:
            depth += 1
        elif k.token_type == TokenType.R_PAREN:
            depth -= 1
        if k.token_type == TokenType.COMMA and depth == 0:
            out.append(cur)
            cur = []
        else:
            cur.append(k)
    if cur:
        out.append(cur)
    return out


# ---------------------------------------------------------------------------- expressions inside statements (policies, bodies)

def analyze_expression(x: Ctx, st: Statement, owner: SymbolInfo, text: str, offset: int, table: dict, role: str,
                       specials: Optional[dict] = None) -> None:
    """Columns of a boolean/value expression whose text starts at file offset `offset`, bound to `table`."""
    if not text.strip():
        return
    try:
        wrapped = "SELECT " + text
        e = sqlglot.parse_one(wrapped, read=x.sg or None)
    except Exception:                                                        # noqa: BLE001
        owner.attributes["expression_unparsed"] = True
        return
    toks = _shift(tokenize(wrapped, x.d), offset - 7)
    sub = Statement(st.index, offset - 7, offset + len(text), wrapped, toks)
    a = Analyzer(x, sub, owner, specials=specials or {})
    scope = Scope()
    scope.sources[(table.get("name") or "").lower()] = Source(table.get("name", ""), "table", table)
    for sel in e.expressions if isinstance(e, exp.Select) else []:
        a.walk_columns(sel, scope, root=sel, role=role)


def _shift(tokens: list[Token], delta: int) -> list[Token]:
    return [Token(t.token_type, t.text, t.line, t.col, t.start + delta, t.end + delta, t.comments) for t in tokens]


# ---------------------------------------------------------------------------- bodies

def analyze_body(x: Ctx, st: Statement, owner: SymbolInfo, text: str, offset: int, language: str, *, specials: Optional[dict] = None,
                 params: Optional[list[str]] = None) -> None:
    """Statements inside a routine or trigger body whose text starts at file offset `offset`."""
    language = (language or "sql").lower()
    try:
        toks = tokenize(text, x.d)
    except Exception:                                                        # noqa: BLE001
        owner.attributes["body_unparsed"] = owner.attributes.get("body_unparsed", 0) + 1
        return
    shifted = _shift(toks, offset)
    variables = {fold(p, False, x.d) for p in (params or [p.get("name") for p in owner.attributes.get("params", []) if p.get("name")]) if p}
    pieces = split_tokens(x.source, [t for t in shifted], x.d)
    done = unparsed = dynamic = 0
    for piece in pieces:
        toks_p = [t for t in piece.tokens if t.token_type != TokenType.COMMENT]
        if not toks_p:
            continue
        toks_p = _expand_pair(x, toks_p, piece.end)
        head = toks_p[0].text.upper()
        lead = None
        for t in toks_p[:12]:
            w = t.text.upper() if t.token_type not in (TokenType.STRING, TokenType.IDENTIFIER) else ""
            if w in ("EXECUTE", "PREPARE"):
                lead = w
                break
            if w not in _SKIP_HEAD and w not in _DML and w:
                break
        if lead is not None:
            dynamic += 1
            continue
        if head == "DECLARE":
            names = _declared(toks_p)
            variables |= {fold(n, False, x.d) for n in names}
            continue
        if head in ("EXECUTE", "PREPARE") and not any(t.text.upper() == "IMMEDIATE" and False for t in toks_p):
            dynamic += 1
            continue
        for sub_toks in _data_statements(toks_p):
            body_text = x.source[sub_toks[0].start: sub_toks[-1].end + 1]
            first = sub_toks[0].text.upper()
            if first == "PERFORM":
                body_text = "SELECT " + body_text[len("PERFORM"):]
            if first == "REPLACE" and len(sub_toks) > 1 and sub_toks[1].text.upper() == "INTO":
                body_text = "INSERT " + body_text[len("REPLACE"):]
            body_text = _strip_tail(body_text)
            sub_start = sub_toks[0].start
            try:
                e = sqlglot.parse_one(body_text, read=x.sg or None)
            except Exception:                                                # noqa: BLE001
                unparsed += 1
                continue
            if isinstance(e, exp.Command):
                unparsed += 1
                continue
            sub_stmt = Statement(st.index, sub_start, sub_start + len(body_text), body_text,
                                 [Token(t.token_type, t.text, t.line, t.col, t.start, t.end, t.comments) for t in sub_toks])
            a = Analyzer(x, sub_stmt, owner, specials=specials if specials is not None else {"new": None, "old": None}, body=True)
            a.ignore = variables
            a.statement(e)
            if a.uses_new_old:
                owner.attributes["uses_new_old"] = True
            done += 1
    owner.attributes["body_statements"] = (owner.attributes.get("body_statements") or 0) + done or None
    if unparsed:
        owner.attributes["body_unparsed"] = (owner.attributes.get("body_unparsed") or 0) + unparsed
    if dynamic:
        owner.attributes["dynamic_sql"] = (owner.attributes.get("dynamic_sql") or 0) + dynamic
    owner.attributes["body_language"] = language


_BOUNDARY = {"LOOP", "THEN", "ELSE", "ELSIF", "ELSEIF"}


def _data_statements(toks: list[Token]):
    """The data statements inside one piece of a body: `IF c THEN UPDATE ...`, `FOR r IN SELECT ... LOOP DELETE ...` yield their SELECT/UPDATE/DELETE
    tokens separately, each ending at the first top-level LOOP / THEN / ELSE (a CASE expression keeps its own THEN / ELSE)."""
    i = 0
    while i < len(toks):
        rel = _data_start(toks[i:])
        if rel is None:
            return
        start = i + rel
        depth = case = 0
        end = len(toks)
        for j in range(start, len(toks)):
            t = toks[j]
            w = t.text.upper() if t.token_type not in (TokenType.STRING, TokenType.IDENTIFIER) else ""
            if t.token_type == TokenType.L_PAREN:
                depth += 1
            elif t.token_type == TokenType.R_PAREN:
                depth -= 1
            elif depth == 0:
                if w == "CASE":
                    case += 1
                elif w == "END" and case > 0:
                    case -= 1
                elif case == 0 and j > start and w in _BOUNDARY:
                    end = j
                    break
        yield toks[start:end]
        i = end + 1


def _declared(toks: list[Token]) -> list[str]:
    """Variable names of a DECLARE section piece: `DECLARE a INT, b TEXT` (MySQL) or the pieces between DECLARE and BEGIN (PostgreSQL)."""
    out = []
    body = toks[1:]
    for grp in _split_commas(body):
        if grp and grp[0].token_type in (TokenType.VAR, TokenType.IDENTIFIER):
            out.append(grp[0].text)
    return out


def _data_start(toks: list[Token]) -> Optional[int]:
    """Index of the first token that begins a data statement, skipping control words that may precede it."""
    for i, t in enumerate(toks[:40]):
        w = t.text.upper() if t.token_type not in (TokenType.STRING, TokenType.IDENTIFIER) else ""
        if w in _DML or w == "PERFORM":
            if w == "REPLACE" and not (i + 1 < len(toks) and toks[i + 1].text.upper() == "INTO"):
                continue
            return i
        if w in _SKIP_HEAD or w == "":
            continue
        if t.token_type in (TokenType.L_PAREN, TokenType.EQ, TokenType.COLON_EQ if hasattr(TokenType, "COLON_EQ") else TokenType.EQ):
            continue
        if w and i < 12 and t.token_type in (TokenType.VAR, TokenType.IDENTIFIER):
            continue                                                         # a condition term between IF and THEN, a variable before :=
    return None


def _strip_tail(text: str) -> str:
    """Remove a trailing `LOOP` / `THEN` / `END IF` that belongs to the surrounding control statement."""
    t = text.rstrip()
    for tail in (" LOOP", " THEN", " END IF", " END LOOP", " END"):
        if t.upper().endswith(tail):
            t = t[: -len(tail)].rstrip()
    return t


# ---------------------------------------------------------------------------- statement handlers

def handle_opaque(x: Ctx, st: Statement, e: Optional[exp.Expression]) -> bool:
    """Read an opaque statement from its tokens. True when it was understood (and entities were emitted)."""
    st.tokens = _expand_command(x, st)
    tk = Toks(st.tokens, x.source)
    first = tk.up()
    if first == "ALTER":
        return _alter(x, st, tk)
    if first == "CREATE":
        tk.i += 1
        tk.or_replace = tk.eat("OR", "REPLACE")
        while tk.up() in ("DEFINER", "ALGORITHM", "SQL", "TEMPORARY", "TEMP", "UNLOGGED") or (tk.peek() is not None and tk.peek().text == "="):
            if tk.up() == "DEFINER":
                tk.i += 1
                tk.eat("=")
                tk.name()
                if tk.peek() is not None and tk.peek().text == "@":
                    tk.i += 2
            else:
                tk.i += 1
        word = tk.up()
        tk.i += 1
        if word == "POLICY":
            return _create_policy(x, st, tk)
        if word in ("FUNCTION", "PROCEDURE"):
            return _routine(x, st, tk, word)
        if word == "TRIGGER":
            return _trigger(x, st, tk)
        if word == "SCHEMA":
            tk.eat("IF", "NOT", "EXISTS")
            n = tk.name()
            if n:
                x.entity("SQL_SCHEMA", n[0], st, None, "schema", {"name": n[0], "dialect": x.d})
                return True
        if word == "EXTENSION":
            tk.eat("IF", "NOT", "EXISTS")
            n = tk.name()
            if n:
                x.entity("SQL_STATEMENT", f"CREATE EXTENSION {n[0]}", st, None, "extension",
                         {"kind": "create_extension", "object": "extension", "name": n[0], "dialect": x.d})
                return True
        if word == "DOMAIN":
            n = tk.name()
            if n:
                tk.eat("AS")
                base = _text(x.source, tk.rest()[:6])
                x.entity("SQL_TYPE", n[0], st, None, "domain", {"name": n[0], "schema": n[1], "domain": True, "definition": clip(base, 200), "dialect": x.d})
                return True
        return False
    if first == "DROP" and tk.up(1) == "POLICY":
        tk.i += 2
        tk.eat("IF", "EXISTS")
        n = tk.name()
        on_table = None
        if tk.eat("ON"):
            t = tk.name()
            on_table = {"name": t[0], "schema": t[1]} if t else None
        if n:
            sym = x.entity("SQL_STATEMENT", f"DROP POLICY {n[0]}", st, None, "drop-policy",
                           {"kind": "drop", "object": "policy", "names": [{"name": n[0]}], "on_table": on_table, "dialect": x.d})
            if on_table:
                x.ref("SQL_TABLE_REF", on_table["name"], st, None, sym, qualifier="drop_policy_on", schema=on_table.get("schema"),
                      offset=_tok_for(tk, on_table["name"]))
            return True
        return False
    if first == "SET":
        return _set(x, st, tk)
    if first == "SAVEPOINT" or (first == "RELEASE") or (first == "ROLLBACK" and tk.up(1) == "TO"):
        x.entity("SQL_STATEMENT", first.title(), st, None, "savepoint", {"kind": "transaction", "op": first.lower(), "dialect": x.d})
        return True
    if first == "DO":
        n_dyn = 1
        tok = next((t for t in st.tokens if t.token_type in (TokenType.HEREDOC_STRING, TokenType.STRING)), None)
        sym = x.entity("SQL_STATEMENT", "DO block", st, None, "do", {"kind": "do", "dialect": x.d})
        if tok is not None:
            off = x.source.find(tok.text, tok.start, tok.end + 1)
            analyze_body(x, st, sym, tok.text, off if off >= 0 else tok.start, "plpgsql", params=[])
        return True
    if first == "RENAME" and tk.up(1) == "TABLE":
        tk.i += 2
        actions = []
        sym = x.entity("SQL_STATEMENT", "RENAME TABLE", st, None, "rename-table", {"kind": "rename_table", "dialect": x.d})
        for grp in _split_commas(tk.rest()):
            sub = Toks(grp, x.source)
            a = sub.name()
            if a is None or not sub.eat("TO"):
                continue
            b = sub.name()
            if b is None:
                continue
            actions.append({"action": "rename_table", "table": {"name": a[0], "schema": a[1]}, "to": {"name": b[0], "schema": b[1]}})
            x.ref("SQL_TABLE_REF", a[0], st, None, sym, qualifier="rename", schema=a[1], offset=a[2].start)
        sym.attributes["actions"] = actions
        return bool(actions)
    if first == "REPLACE" and tk.up(1) == "INTO":
        text = "INSERT " + x.source[st.start + len("REPLACE"): st.end]
        try:
            e2 = sqlglot.parse_one(text, read=x.sg or None)
        except Exception:                                                    # noqa: BLE001
            return False
        sub = Statement(st.index, st.start, st.end, text, st.tokens)
        sym = x.entity("SQL_STATEMENT", "REPLACE", st, None, "replace", {"kind": "insert", "replace": True, "dialect": x.d})
        a = Analyzer(x, sub, sym)
        a.statement(e2)
        sym.attributes.update(statement_attributes(a, e2, "insert"))
        sym.attributes["replace"] = True
        return True
    if first in ("LOCK", "UNLOCK") or first.startswith(("LOCK ", "UNLOCK ")):
        x.entity("SQL_STATEMENT", first.title() + " tables", st, None, "lock", {"kind": "lock", "dialect": x.d})
        return True
    if first == "CALL":
        tk.i += 1
        n = tk.name()
        if n:
            sym = x.entity("SQL_STATEMENT", f"CALL {n[0]}", st, None, "call", {"kind": "call", "procedure": n[0], "schema": n[1], "dialect": x.d})
            x.ref("SQL_FUNCTION_REF", n[0], st, None, sym, qualifier="call", schema=n[1], offset=n[2].start, procedure=True)
            return True
    return False


def _expand_pair(x: Ctx, toks: list[Token], end: int) -> list[Token]:
    """The same expansion for a piece of a body: (COMMAND, STRING) -> the command word followed by the tokens of the rest."""
    if len(toks) == 2 and toks[1].token_type == TokenType.STRING and toks[0].token_type != TokenType.STRING:
        rest = toks[1].text
        at = x.source.find(rest, toks[0].end + 1, end + 1)
        if at >= 0:
            try:
                return [toks[0], *_shift(tokenize(rest, x.d), at)]
            except Exception:                                                # noqa: BLE001
                return toks
    return toks


def _expand_command(x: Ctx, st: Statement) -> list[Token]:
    """
    The tokenizer turns the rest of some statements (RENAME, REPLACE, SAVEPOINT, DO, LOCK TABLES, CALL ...) into ONE string token. Re-tokenize
    that text, in place, so the rest of the statement can be read like any other.
    """
    toks = st.tokens
    if len(toks) == 2 and toks[1].token_type == TokenType.STRING and toks[0].token_type != TokenType.STRING:
        rest = toks[1].text
        at = x.source.find(rest, toks[0].end + 1, st.end + 1)
        if at < 0:
            return toks
        try:
            sub = tokenize(rest, x.d)
        except Exception:                                                    # noqa: BLE001
            return toks
        return [toks[0], *_shift(sub, at)]
    return toks


def _tok_for(tk: Toks, name: str) -> Optional[int]:
    for t in tk.t:
        if t.text.lower() == name.lower():
            return t.start
    return None


def _set(x: Ctx, st: Statement, tk: Toks) -> bool:
    tk.i += 1
    tk.eat("LOCAL") or tk.eat("SESSION")
    word = tk.up()
    if word == "SEARCH_PATH":
        tk.i += 1
        if not (tk.eat("TO") or tk.eat("=")):
            return False
        schemas = []
        for grp in _split_commas(tk.rest()):
            if grp:
                schemas.append(grp[0].text.strip("'\""))
        x.entity("SQL_STATEMENT", "SET search_path", st, None, "search-path", {"kind": "set_search_path", "schemas": schemas, "dialect": x.d})
        return True
    if word == "SCHEMA":
        tk.i += 1
        n = tk.peek()
        if n is not None:
            x.entity("SQL_STATEMENT", "SET SCHEMA", st, None, "set-schema", {"kind": "set_search_path", "schemas": [n.text.strip("'\"")], "dialect": x.d})
            return True
    return False


def _alter(x: Ctx, st: Statement, tk: Toks) -> bool:
    tk.i += 1
    if tk.up() == "TABLE":
        tk.i += 1
        tk.eat("IF", "EXISTS")
        tk.eat("ONLY")
        n = tk.name()
        if n is None:
            return False
        actions = []
        for grp in _split_commas(tk.rest()):
            w = [t.text.upper() for t in grp[:6]]
            joined = " ".join(w)
            if "ROW LEVEL SECURITY" in joined:
                mode = w[0] if w[0] in ("ENABLE", "DISABLE", "FORCE") else ("NO FORCE" if w[:2] == ["NO", "FORCE"] else w[0])
                actions.append({"action": "row_level_security", "mode": mode.lower()})
        if not actions:
            return False
        sym = x.entity("SQL_STATEMENT", f"ALTER TABLE {n[0]}", st, None, "alter-table",
                       {"kind": "alter_table", "object": "table", "name": n[0], "schema": n[1], "actions": actions, "dialect": x.d,
                        "text": clip(" ".join(x.source[st.start:st.end].split()), 300)})
        x.ref("SQL_TABLE_REF", n[0], st, None, sym, qualifier="alter", schema=n[1], offset=n[2].start)
        return True
    if tk.up() == "POLICY":
        tk.i += 1
        n = tk.name()
        if n is None:
            return False
        on = None
        if tk.eat("ON"):
            t = tk.name()
            on = t
        sym = x.entity("SQL_STATEMENT", f"ALTER POLICY {n[0]}", st, None, "alter-policy",
                       {"kind": "alter_policy", "name": n[0], "on_table": {"name": on[0], "schema": on[1]} if on else None, "dialect": x.d})
        if on:
            x.ref("SQL_TABLE_REF", on[0], st, None, sym, qualifier="alter_policy_on", schema=on[1], offset=on[2].start)
        return True
    return False


def _create_policy(x: Ctx, st: Statement, tk: Toks) -> bool:
    name = tk.name()
    if name is None or not tk.eat("ON"):
        return False
    table = tk.name()
    if table is None:
        return False
    attrs: dict[str, Any] = {"policy_name": name[0], "table": table[0], "schema": table[1], "permissive": True, "command": "ALL", "roles": [], "dialect": x.d}
    using_group: list[Token] = []
    check_group: list[Token] = []
    while tk.peek() is not None:
        w = tk.up()
        if w == "AS":
            tk.i += 1
            attrs["permissive"] = tk.up() != "RESTRICTIVE"
            tk.i += 1
        elif w == "FOR":
            tk.i += 1
            attrs["command"] = tk.up()
            tk.i += 1
        elif w == "TO":
            tk.i += 1
            roles = []
            while tk.peek() is not None and tk.up() not in ("USING", "WITH"):
                if tk.peek().text != ",":
                    roles.append(tk.peek().text)
                tk.i += 1
            attrs["roles"] = roles
        elif w == "USING":
            tk.i += 1
            using_group = tk.group()
        elif w == "WITH" and tk.up(1) == "CHECK":
            tk.i += 2
            check_group = tk.group()
        else:
            tk.i += 1
    if using_group:
        attrs["using"] = clip(_text(x.source, using_group), 300)
    if check_group:
        attrs["with_check"] = clip(_text(x.source, check_group), 300)
    sym = x.entity("SQL_POLICY", name[0], st, None, "policy", attrs)
    x.ref("SQL_TABLE_REF", table[0], st, None, sym, qualifier="policy_table", schema=table[1], offset=table[2].start)
    tparts = {"name": table[0], "schema": table[1]}
    for grp, role in ((using_group, "policy_using"), (check_group, "policy_check")):
        if grp:
            analyze_expression(x, st, sym, _text(x.source, grp), grp[0].start, tparts, role)
    return True


def _params(x: Ctx, toks: list[Token]) -> list[dict]:
    out = []
    for grp in _split_commas(toks):
        if not grp:
            continue
        i, mode = 0, None
        if grp[0].text.upper() in ("IN", "OUT", "INOUT", "VARIADIC"):
            mode = grp[0].text.upper()
            i = 1
        rest = grp[i:]
        default = None
        for j, t in enumerate(rest):
            if t.text.upper() == "DEFAULT" or t.text == "=":
                default = clip(_text(x.source, rest[j + 1:]), 60)
                rest = rest[:j]
                break
        if len(rest) >= 2:
            out.append({k: v for k, v in dict(name=rest[0].text, type=clip(_text(x.source, rest[1:]), 60), mode=mode, default=default).items() if v})
        elif rest:
            out.append({k: v for k, v in dict(type=rest[0].text, mode=mode).items() if v})
    return out


def _routine(x: Ctx, st: Statement, tk: Toks, kind: str) -> bool:
    n = tk.name()
    if n is None:
        return False
    params = _params(x, tk.group())
    attrs: dict[str, Any] = {"name": n[0], "schema": n[1], "params": params, "dialect": x.d, "or_replace": tk.or_replace or None}
    body_tokens: list[Token] = []
    body_kind = None
    while tk.peek() is not None:
        w = tk.up()
        k = tk.peek()
        if w == "RETURNS":
            tk.i += 1
            if tk.up() == "TABLE":
                tk.i += 1
                tk.group()
                attrs["returns"], attrs["returns_table"] = "TABLE", True
            else:
                start = tk.i
                while tk.peek() is not None and tk.up() not in ("LANGUAGE", "AS", "BEGIN", "RETURN", "SECURITY", "DETERMINISTIC", "NOT", "COMMENT", "SQL",
                                                                 "IMMUTABLE", "STABLE", "VOLATILE", "PARALLEL", "COST", "CONTAINS", "READS", "MODIFIES"):
                    tk.i += 1
                attrs["returns"] = clip(_text(x.source, tk.t[start:tk.i]), 80)
        elif w == "LANGUAGE":
            tk.i += 1
            attrs["language"] = (tk.peek().text if tk.peek() else "").lower()
            tk.i += 1
        elif w in ("IMMUTABLE", "STABLE", "VOLATILE"):
            attrs["volatility"] = w.lower()
            tk.i += 1
        elif w == "SECURITY":
            attrs["security"] = tk.up(1).lower()
            tk.i += 2
        elif w == "DETERMINISTIC":
            attrs["deterministic"] = True
            tk.i += 1
        elif w == "AS":
            tk.i += 1
            k2 = tk.peek()
            if k2 is not None and k2.token_type in (TokenType.HEREDOC_STRING, TokenType.STRING):
                body_tokens, body_kind = [k2], "string"
                tk.i += 1
            else:
                body_tokens, body_kind = tk.rest(), "tokens"
        elif w in ("BEGIN", "RETURN") or (w == "SET" and False):
            body_tokens, body_kind = tk.rest(), "tokens"
        else:
            tk.i += 1
    sym = x.entity("SQL_FUNCTION" if kind == "FUNCTION" else "SQL_PROCEDURE", n[0], st, None, kind.lower(), attrs,
                   signature=clip(" ".join(x.source[st.start:st.end].split()), 160))
    if body_kind == "string" and body_tokens:
        tok = body_tokens[0]
        off = x.source.find(tok.text, tok.start, tok.end + 1)
        lang = attrs.get("language") or "sql"
        analyze_body(x, st, sym, tok.text, off if off >= 0 else tok.start, lang, params=[p.get("name") for p in params if p.get("name")])
    elif body_tokens:
        text = _text(x.source, body_tokens)
        analyze_body(x, st, sym, text, body_tokens[0].start, attrs.get("language") or "sql", params=[p.get("name") for p in params if p.get("name")])
    return True


def _trigger(x: Ctx, st: Statement, tk: Toks) -> bool:
    n = tk.name()
    if n is None:
        return False
    timing = tk.up() if tk.up() in ("BEFORE", "AFTER") else ("INSTEAD OF" if tk.up() == "INSTEAD" else None)
    tk.i += 2 if timing == "INSTEAD OF" else 1
    events = []
    while tk.peek() is not None and tk.up() != "ON":
        if tk.up() in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
            events.append({"event": tk.up()})
        tk.i += 1
    if not tk.eat("ON"):
        return False
    table = tk.name()
    if table is None:
        return False
    attrs: dict[str, Any] = {"trigger_name": n[0], "table": table[0], "schema": table[1], "timing": timing, "events": events, "dialect": x.d,
                             "or_replace": tk.or_replace or None}
    body: list[Token] = []
    while tk.peek() is not None:
        w = tk.up()
        if w == "FOR" and tk.up(1) == "EACH":
            attrs["for_each"] = tk.up(2)
            tk.i += 3
        elif w in ("FOLLOWS", "PRECEDES"):
            tk.i += 2
        elif w == "EXECUTE":
            tk.i += 1
            tk.eat("FUNCTION") or tk.eat("PROCEDURE")
            fn = tk.name()
            if fn:
                attrs["function"] = fn[0]
                attrs["_fn"] = fn
            tk.group()
        else:
            body = tk.rest()
    fn = attrs.pop("_fn", None)
    sym = x.entity("SQL_TRIGGER", n[0], st, None, "trigger", attrs)
    x.ref("SQL_TABLE_REF", table[0], st, None, sym, qualifier="trigger_table", schema=table[1], offset=table[2].start)
    if fn:
        x.ref("SQL_TRIGGER_FUNCTION", fn[0], st, None, sym, qualifier="execute", schema=fn[1], offset=fn[2].start)
    if body:
        tparts = {"name": table[0], "schema": table[1]}
        specials = {"new": tparts, "old": tparts}
        analyze_body(x, st, sym, _text(x.source, body), body[0].start, "sql", specials=specials, params=[])
    return True
