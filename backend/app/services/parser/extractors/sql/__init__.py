"""
SQL extraction (design doc 17, section 6): a common framework with explicit dialects (standard, MySQL, PostgreSQL).

  dialects.py    dialect names, detection (directive, option, path, content), identifier folding rules
  splitter.py    statement boundaries with locations (quotes, comments, dollar quoting, MySQL DELIMITER, BEGIN..END bodies)
  migrations.py  migration file conventions (Flyway, golang-migrate, dbmate/goose markers, Prisma, Rails/Knex timestamps) -> an order key
  names.py       identifier parts, positions
  ddl.py         CREATE / ALTER / DROP / RENAME / COMMENT -> entities
  dml.py         SELECT / INSERT / UPDATE / DELETE / MERGE -> statement entities and bound table/column references (scope analysis)
  opaque.py      constructs the parser library returns as opaque commands (policies, RLS, function bodies, ...), read from tokens
  extractor.py   orchestration

Parser library: sqlglot (MIT). pglast was rejected: GPL-3.0 and PostgreSQL only. sqlparse: a tokenizer without structure or
dialects. Nothing is ever executed against a database.
"""
