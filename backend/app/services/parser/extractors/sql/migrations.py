"""
Migration conventions, read from the PATH and from marker comments (never from a database). A file is a migration when its path or marker says so;
the result is an order key the resolver sorts by, so `ALTER TABLE` in `V3__...` is applied after `CREATE TABLE` in `V1__...`.

  Flyway            V<version>__<name>.sql, R__<name>.sql (repeatable: after all versioned), U<version>__ (undo)
  golang-migrate    <version>_<name>.up.sql / .down.sql
  Prisma            migrations/<timestamp>_<name>/migration.sql
  dbmate / goose    `-- migrate:up` / `-- migrate:down` and `-- +goose Up` / `-- +goose Down` markers (statements after Down are not applied)
  Rails / Knex / sqlx / sqitch  <timestamp>_<name>.sql inside a directory called migrations / migrate / db/migrate
  numbered          001_init.sql, 0002-add.sql inside such a directory

A file in a migrations directory with no recognisable number is still a migration (`order_key` falls back to the path). Anything else is a `script`.
`direction` is "up", "down" or "both"; a down migration (or the part of a file after a Down marker) is not applied to the schema state.
"""
from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Optional

_DIR_NAMES = {"migrations", "migration", "migrate", "evolutions", "changelog", "changesets", "db_migrations", "dbmigrations"}
_FLYWAY = re.compile(r"^([VUR])(\d[\d._]*)?__(.+)\.sql$", re.I)
_UPDOWN = re.compile(r"^(\d+)[_\-](.+)\.(up|down)\.sql$", re.I)
_NUMBERED = re.compile(r"^(\d{1,20})[_\-.](.+)\.sql$", re.I)
_PLAIN_NUMBER = re.compile(r"^(\d{1,20})\.sql$", re.I)


def _version_key(v: str) -> tuple:
    parts = re.split(r"[._]", v)
    return tuple(int(p) for p in parts if p.isdigit())


def classify(path: str) -> Optional[dict]:
    """Migration metadata for a path, or None when the path is not a migration by convention."""
    out = _classify(path)
    if out is not None and path.lower().endswith(".down.sql"):
        out["direction"] = "down"                                  # `<name>.down.sql` is an undo whatever the tool
    return out


def _classify(path: str) -> Optional[dict]:
    p = PurePosixPath(path.replace("\\", "/"))
    name = p.name
    parents = [x.lower() for x in p.parts[:-1]]
    in_dir = any(x in _DIR_NAMES for x in parents)
    m = _FLYWAY.match(name)
    if m:
        kind, ver, title = m.group(1).upper(), m.group(2), m.group(3)
        if kind == "R":
            return dict(tool="flyway", version=None, order_key=[1, 0], name=title, direction="up", repeatable=True)
        direction = "down" if kind == "U" else "up"
        return dict(tool="flyway", version=ver, order_key=[0, *_version_key(ver or "0")], name=title, direction=direction)
    m = _UPDOWN.match(name)
    if m:
        return dict(tool="golang-migrate", version=m.group(1), order_key=[0, int(m.group(1))], name=m.group(2),
                    direction=m.group(3).lower())
    if name.lower() == "migration.sql" and len(parents) >= 2 and parents[-2] == "migrations":
        m2 = re.match(r"^(\d+)_(.+)$", p.parts[-2 + -0] if False else p.parts[-2])
        m2 = re.match(r"^(\d+)_(.+)$", p.parts[-2])
        if m2:
            return dict(tool="prisma", version=m2.group(1), order_key=[0, int(m2.group(1))], name=m2.group(2), direction="up")
    if in_dir:
        m = _NUMBERED.match(name)
        if m:
            return dict(tool="numbered", version=m.group(1), order_key=[0, int(m.group(1))], name=m.group(2), direction="both")
        m = _PLAIN_NUMBER.match(name)
        if m:
            return dict(tool="numbered", version=m.group(1), order_key=[0, int(m.group(1))], name="", direction="both")
        return dict(tool="directory", version=None, order_key=[2, 0], name=PurePosixPath(name).stem, direction="both")
    return None


def down_marker_offset(source: str) -> Optional[int]:
    """Character offset where a Down section starts (dbmate `-- migrate:down`, goose `-- +goose Down`), or None."""
    pos = 0
    for line in source.split("\n"):
        s = line.strip().lower()
        if s.startswith("--"):
            body = s[2:].strip()
            if body.startswith("migrate:down") or body.startswith("+goose down"):
                return pos
        pos += len(line) + 1
    return None


def has_up_marker(source: str) -> bool:
    for line in source.split("\n")[:50]:
        body = line.strip().lower().lstrip("-").strip()
        if body.startswith("migrate:up") or body.startswith("+goose up"):
            return True
    return False
