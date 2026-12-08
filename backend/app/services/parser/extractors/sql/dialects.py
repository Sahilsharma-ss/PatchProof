"""
Dialects and how one is chosen. Three are supported:

  standard   sqlglot's base dialect (ANSI-like). Used when nothing says otherwise; constructs it cannot parse are kept as unparsed statements
  mysql      MySQL / MariaDB: backtick quoting, AUTO_INCREMENT, ENGINE=, inline KEY/INDEX/FULLTEXT, ON DUPLICATE KEY, DELIMITER scripts
  postgres   PostgreSQL: dollar quoting, `::` casts, SERIAL, schemas, policies, enums, materialized views, plpgsql bodies

Choice, strongest first: a `-- dialect: <name>` directive in the first lines; the extractor option; a path segment (`mysql/`, `postgres/`,
`pg/`...); content features. Content features are counted from the TOKENS of the file (so a keyword inside a string or comment counts for nothing).
A tie or no feature gives `standard`. The result records where it came from and the features, so a reader can tell a guess from a declaration.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

STANDARD, MYSQL, POSTGRES = "standard", "mysql", "postgres"
DIALECTS = (STANDARD, MYSQL, POSTGRES)
SQLGLOT_NAME = {STANDARD: "", MYSQL: "mysql", POSTGRES: "postgres"}
_ALIASES = {"mariadb": MYSQL, "mysql": MYSQL, "postgres": POSTGRES, "postgresql": POSTGRES, "pg": POSTGRES, "psql": POSTGRES,
            "standard": STANDARD, "ansi": STANDARD, "sql": STANDARD}

_PATH_HINTS = {"mysql": MYSQL, "mariadb": MYSQL, "postgres": POSTGRES, "postgresql": POSTGRES, "pg": POSTGRES, "psql": POSTGRES,
               "pgsql": POSTGRES}

_MYSQL_WORDS = {"AUTO_INCREMENT", "ENGINE", "UNSIGNED", "DELIMITER", "STRAIGHT_JOIN", "ZEROFILL", "TINYINT", "MEDIUMINT",
                "DUPLICATE", "SHOW", "LOCK", "UNLOCK", "SQL_CALC_FOUND_ROWS", "FULLTEXT", "CHARSET", "UTF8MB4"}
_PG_WORDS = {"SERIAL", "BIGSERIAL", "SMALLSERIAL", "RETURNING", "EXTENSION", "POLICY", "PLPGSQL", "ILIKE", "TIMESTAMPTZ",
             "JSONB", "CONFLICT", "MATERIALIZED", "CONCURRENTLY", "LATERAL", "PERFORM", "TABLESPACE", "UNLOGGED", "VACUUM",
             "SECURITY", "BYTEA", "INET", "CITEXT"}


def normalize_name(name: Optional[str]) -> Optional[str]:
    return _ALIASES.get((name or "").strip().lower())


@dataclass
class DialectChoice:
    dialect: str = STANDARD
    source: str = "default"                   # directive | option | path | content | default
    features: list[str] = field(default_factory=list)

    @property
    def sqlglot(self) -> str:
        return SQLGLOT_NAME[self.dialect]


def choose(path: str, source: str, option: Optional[str] = None, tokens=None) -> DialectChoice:
    """`tokens`: sqlglot tokens of the file (standard tokenizer), used only for the content features."""
    for line in source.splitlines()[:5]:
        s = line.strip().lstrip("-/*# ").strip().lower()
        if s.startswith("dialect:"):
            d = normalize_name(s.split(":", 1)[1].strip().split()[0] if s.split(":", 1)[1].strip() else "")
            if d:
                return DialectChoice(d, "directive", [f"directive:{d}"])
    d = normalize_name(option)
    if d:
        return DialectChoice(d, "option", [f"option:{d}"])
    for seg in path.lower().replace("\\", "/").split("/")[:-1]:
        if seg in _PATH_HINTS:
            return DialectChoice(_PATH_HINTS[seg], "path", [f"path:{seg}"])
    base = path.lower().rsplit("/", 1)[-1]
    for hint, dd in _PATH_HINTS.items():
        if f".{hint}." in base or base.startswith(f"{hint}_") or base.startswith(f"{hint}-"):
            return DialectChoice(dd, "path", [f"file:{hint}"])
    if tokens:
        my, pg = [], []
        for t in tokens:
            text = (t.text or "").upper()
            tt = str(t.token_type)
            if "IDENTIFIER" in tt and (t.text and source[t.start:t.start + 1] == "`"):
                my.append("backtick_identifier")
            elif tt.endswith("DCOLON"):
                pg.append("::")
            elif tt.endswith("HEREDOC_STRING") or (tt.endswith("STRING") and source[t.start:t.start + 2] == "$$"):
                pg.append("dollar_quoting")
            elif text in _MYSQL_WORDS:
                my.append(text.lower())
            elif text in _PG_WORDS:
                pg.append(text.lower())
        if len(set(my)) > len(set(pg)):
            return DialectChoice(MYSQL, "content", sorted(set(my))[:8])
        if len(set(pg)) > len(set(my)):
            return DialectChoice(POSTGRES, "content", sorted(set(pg))[:8])
    return DialectChoice(STANDARD, "default", [])


# ---------------------------------------------------------------------------- identifier rules (used by extractor and resolver)

def fold(name: str, quoted: bool, dialect: str) -> str:
    """
    The key under which an identifier is compared.
      postgres  unquoted -> lower case; quoted -> exact
      mysql     column / index / alias names are case-insensitive; table and schema names depend on the server's
                lower_case_table_names (case-sensitive on Linux by default). The key is lower case for both; the resolver adds the caveat
                `case_differs` when a link needed the folding for a table
      standard  unquoted -> case-insensitive, quoted -> exact
    """
    if dialect == POSTGRES:
        return name if quoted else name.lower()
    if dialect == MYSQL:
        return name.lower()
    return name if quoted else name.lower()
