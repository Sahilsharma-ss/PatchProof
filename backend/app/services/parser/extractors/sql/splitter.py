"""
Statement boundaries. A statement is the token range between two top-level semicolons; the tokenizer (sqlglot's, per dialect) handles quoting,
comments and PostgreSQL dollar quoting, so a `;` inside a string, a comment or `$$ ... $$` never splits. Two cases the tokenizer cannot see:

  * MySQL `DELIMITER //` scripts: the directive lines change the terminator; the text between them is split on the custom terminator
    (quotes and comments respected) and the directive lines themselves are not statements.
  * stored routines whose BODY contains semicolons (MySQL/standard `CREATE PROCEDURE ... BEGIN ...; ...; END`): within a CREATE
    PROCEDURE/FUNCTION/TRIGGER/EVENT the split waits for the matching END (BEGIN and CASE open, END closes, `END IF/LOOP/WHILE/REPEAT` do not).

Offsets are CHARACTER offsets into the file; `Statement.start`/`end` are inclusive/exclusive.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from sqlglot.tokens import Token, TokenType, Tokenizer

from .dialects import MYSQL, POSTGRES, SQLGLOT_NAME

_ROUTINE_KINDS = {"PROCEDURE", "FUNCTION", "TRIGGER", "EVENT"}
_END_COMPOUND = {"IF", "LOOP", "WHILE", "REPEAT"}


@dataclass
class Statement:
    index: int
    start: int
    end: int
    text: str
    tokens: list[Token] = field(default_factory=list)
    error: Optional[str] = None                        # tokenization problem
    terminator: str = ";"


def tokenize(source: str, dialect: str) -> list[Token]:
    from sqlglot.dialects.dialect import Dialect
    d = Dialect.get_or_raise(SQLGLOT_NAME[dialect] or None)
    return d.tokenize(source)


def _is_routine_start(tokens: list[Token]) -> bool:
    kw = [t.text.upper() for t in tokens[:12] if t.token_type != TokenType.COMMENT]
    if not kw or kw[0] != "CREATE":
        return False
    return any(w in _ROUTINE_KINDS for w in kw[1:10])


def split_tokens(source: str, tokens: list[Token], dialect: str) -> list[Statement]:
    out: list[Statement] = []
    cur: list[Token] = []
    depth = 0
    routine = False

    def flush(stop: int) -> None:
        nonlocal cur, depth, routine
        if cur:
            out.append(Statement(len(out), cur[0].start, stop, source[cur[0].start:stop], cur))
        cur, depth, routine = [], 0, False

    i = 0
    while i < len(tokens):
        t = tokens[i]
        text = t.text.upper() if t.token_type not in (TokenType.STRING, TokenType.IDENTIFIER) else ""
        if t.token_type == TokenType.SEMICOLON and depth <= 0:
            flush(t.end + 1)
            i += 1
            continue
        if len(cur) <= 12:
            routine = _is_routine_start(cur + [t])
        if routine:
            nxt = tokens[i + 1].text.upper() if i + 1 < len(tokens) else ""
            if text in ("BEGIN", "CASE"):
                depth += 1
            elif text == "END":
                if nxt in _END_COMPOUND:                  # END IF / LOOP / WHILE / REPEAT close their own opener, not a BEGIN
                    cur.append(t)
                    cur.append(tokens[i + 1])
                    i += 2
                    continue
                depth -= 1
                if nxt == "CASE":                         # END CASE: one token pair
                    cur.append(t)
                    cur.append(tokens[i + 1])
                    i += 2
                    continue
        cur.append(t)
        i += 1
    if cur:
        flush(cur[-1].end + 1)
    return out


def split_with_delimiters(source: str, dialect: str) -> tuple[list[Statement], list[dict]]:
    """
    Statements of `source`, plus the DELIMITER directives found ([{"line": n, "delimiter": "//"}]). Without a directive this is
    `split_tokens` over the whole file.
    """
    lines = source.split("\n")
    if not any(l.strip().upper().startswith("DELIMITER") for l in lines):
        try:
            toks = tokenize(source, dialect)
        except Exception as exc:                        # unterminated quote etc.
            return [Statement(0, 0, len(source), source, [], f"tokenize: {exc}")], []
        return split_tokens(source, toks, dialect), []
    out: list[Statement] = []
    directives: list[dict] = []
    delim = ";"
    offset = 0
    seg_start = 0
    seg_lines: list[tuple[int, str]] = []                # (offset, text) of the current segment's lines

    def flush_segment(upto: int) -> None:
        text = source[seg_start:upto]
        if not text.strip():
            return
        if delim == ";":
            try:
                toks = tokenize(text, dialect)
                for st in split_tokens(text, toks, dialect):
                    st.start += seg_start
                    st.end += seg_start
                    for tk in st.tokens:
                        tk.start += seg_start
                        tk.end += seg_start
                    st.index = len(out)
                    out.append(st)
            except Exception as exc:
                out.append(Statement(len(out), seg_start, upto, text, [], f"tokenize: {exc}"))
        else:
            for a, b in _split_custom(text, delim):
                piece = text[a:b]
                if piece.strip():
                    s0 = seg_start + a
                    out.append(Statement(len(out), s0 + (len(piece) - len(piece.lstrip())), seg_start + b, piece.strip(), [],
                                         None, delim))

    for n, line in enumerate(lines, 1):
        stripped = line.strip()
        if stripped.upper().startswith("DELIMITER ") or stripped.upper() == "DELIMITER":
            flush_segment(offset)
            new = stripped[9:].strip() or ";"
            directives.append({"line": n, "delimiter": new})
            delim = new
            seg_start = offset + len(line) + 1
        offset += len(line) + 1
    flush_segment(len(source))
    for st in out:
        if not st.tokens and st.error is None:
            try:
                st.tokens = [Token(t.token_type, t.text, t.line, t.col, t.start + st.start, t.end + st.start, t.comments)
                             for t in tokenize(st.text, dialect)]
            except Exception as exc:
                st.error = f"tokenize: {exc}"
    return out, directives


def _split_custom(text: str, delim: str) -> list[tuple[int, int]]:
    """Ranges of `text` between occurrences of `delim` that are outside quotes and comments."""
    parts: list[tuple[int, int]] = []
    i, start, n = 0, 0, len(text)
    while i < n:
        c = text[i]
        if c in "'\"`":
            q = c
            i += 1
            while i < n and text[i] != q:
                i += 2 if text[i] == "\\" else 1
            i += 1
            continue
        if text.startswith("--", i) or text[i] == "#":
            nl = text.find("\n", i)
            i = n if nl < 0 else nl + 1
            continue
        if text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
            continue
        if text.startswith(delim, i):
            parts.append((start, i))
            i += len(delim)
            start = i
            continue
        i += 1
    if text[start:].strip():
        parts.append((start, n))
    return parts
