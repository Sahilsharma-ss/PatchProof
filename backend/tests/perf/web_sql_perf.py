"""
HTML/CSS/SQL performance on a synthetic repository (not part of the test suite; run by hand):

    DATABASE_URL_TEST=... DB_SSLMODE=disable DATABASE_URL=$DATABASE_URL_TEST python3 -m tests.perf.web_sql_perf [pages]

Shape: N HTML pages each linking one of a few shared stylesheets and a script, with ids/classes that the CSS and a
JS file refer to; a few large stylesheets; a migration chain of ~N/5 CREATE TABLE/ALTER files plus a Python module with
embedded SQL. Reports wall time and peak Python memory for scan, full resolution, an unchanged incremental run, a
shared-stylesheet edit and a late-migration edit. One machine, one local PostgreSQL: indicative, not a benchmark.
It creates and deletes its own repository; never point it at a database you care about.
"""
from __future__ import annotations

import os
import resource
import shutil
import sys
import tempfile
import time
import tracemalloc
import uuid
from pathlib import Path

from sqlalchemy import create_engine, delete, func, select
from sqlalchemy.orm import Session

from app.resolution.service import ChangeSet, refresh_statistics, resolve_incremental, resolve_snapshot
from app.services.parser.parser_manager import ParserManager
from app.services.repository_persistence import persist_parse_result
from database.models import EntityReference, File, Repository, Snapshot, Symbol

N_CSS = 4


def generate(root: Path, pages: int) -> dict[str, str]:
    (root / "css").mkdir(parents=True)
    (root / "js").mkdir()
    (root / "pages").mkdir()
    (root / "migrations").mkdir()
    for c in range(N_CSS):
        rules = [f".c{c}-k{k} {{ color: #{k % 10}{k % 10}{k % 10}; margin: {k}px; }}\n#id{c}-{k} > .c{c}-k{k} {{ padding: 1px; }}" for k in range(400)]
        (root / "css" / f"s{c}.css").write_text("\n".join(rules) + "\n")
    (root / "js" / "app.js").write_text("\n".join(f'document.getElementById("id0-{k}");' for k in range(200)) + "\n")
    for p in range(pages):
        c = p % N_CSS
        body = "".join(f'<div id="id{c}-{k}" class="c{c}-k{k}"><span class="c{c}-k{k + 1}">x</span></div>\n' for k in range(p % 40, p % 40 + 15))
        (root / "pages" / f"p{p}.html").write_text(
            f'<!doctype html><html><head><link rel="stylesheet" href="../css/s{c}.css"><script src="../js/app.js"></script></head>\n<body>\n{body}<a href="p{(p + 1) % pages}.html">next</a></body></html>\n')
    tables = max(10, pages // 5)
    for t in range(tables):
        ref = f", parent_id INT REFERENCES t{t - 1}(id)" if t else ""
        (root / "migrations" / f"{t:04d}_t{t}.sql").write_text(f"CREATE TABLE t{t} (id SERIAL PRIMARY KEY, name TEXT NOT NULL, n INT{ref});\nCREATE INDEX i{t} ON t{t}(name);\n")
        if t % 3 == 0:
            (root / "migrations" / f"{t:04d}_t{t}_b.sql").write_text(f"ALTER TABLE t{t} ADD COLUMN extra{t} TEXT;\n")
    (root / "repo.py").write_text("\n".join(f'def q{t}(cur):\n    cur.execute("SELECT id, name FROM t{t} WHERE n > 1")\n' for t in range(tables)))
    return {"css": "css/s0.css", "migration": f"migrations/{tables - 1:04d}_t{tables - 1}.sql"}


def main(pages: int = 500) -> None:
    url = os.environ["DATABASE_URL_TEST"]
    engine = create_engine(url, connect_args={"sslmode": os.getenv("DB_SSLMODE", "require")})
    root = Path(tempfile.mkdtemp(prefix="wsperf-"))
    edits = generate(root, pages)
    with Session(engine) as db:
        n = int(uuid.uuid4().int % 10**9) * 1000
        repo = Repository(github_repo_id=n, repo_name="perf", full_name=f"perf/ws-{n}", clone_url="https://example.invalid/x.git")
        db.add(repo)
        db.flush()
        snap = Snapshot(repo_id=repo.repo_id, kind="MAIN", commit_sha="a" * 40, status="BUILDING")
        db.add(snap)
        db.flush()
        rid, sid = repo.repo_id, snap.snapshot_id

        def timed(label, fn):
            tracemalloc.start()
            t = time.perf_counter()
            out = fn()
            dt = time.perf_counter() - t
            peak = tracemalloc.get_traced_memory()[1] / 1e6
            tracemalloc.stop()
            print(f"{label:<34} {dt:7.2f} s   peak {peak:7.1f} MB (python allocations)")
            return out

        def scan():
            r = persist_parse_result(db, rid, sid, ParserManager(repo_root=root).parse_repository(), root)
            db.flush()
            refresh_statistics(db)
            return r

        timed("scan (parse + persist + analyze)", scan)
        counts = {m.__tablename__: db.scalar(select(func.count()).select_from(m).where(m.repo_id == rid)) for m in (File, Symbol, EntityReference)}
        print("rows:", counts)
        out = timed("full resolution", lambda: resolve_snapshot(db, rid, sid))
        db.flush()
        for lang, r in out.resolvers.items():
            print(f"  {lang}: files={getattr(r, 'files', '?')}")
        out = timed("incremental, nothing changed", lambda: resolve_incremental(db, rid, sid, changes=ChangeSet(set(), False)))

        def edit(path: str, extra: str):
            p = root / path
            p.write_text(p.read_text() + extra)
            t = time.perf_counter()
            parsed = ParserManager(repo_root=root).parse_repository()
            t_parse = time.perf_counter() - t
            t = time.perf_counter()
            s = persist_parse_result(db, rid, sid, parsed, root)
            db.flush()
            t_persist = time.perf_counter() - t
            t = time.perf_counter()
            out = resolve_incremental(db, rid, sid, changes=ChangeSet({f for f, _ in s.changed}, bool(s.added or s.deleted)))
            print(f"    parse {t_parse:.2f} s, persist {t_persist:.2f} s, resolve {time.perf_counter() - t:.2f} s")
            for lang, r in out.resolvers.items():
                print(f"    {lang}: dirty {getattr(r, 'dirty_files', '?')} of {getattr(r, 'files', '?')}")
            return out

        timed("incremental, shared CSS edit", lambda: edit(edits["css"], "\n.added-rule { color: red; }\n"))
        timed("incremental, last migration edit", lambda: edit(edits["migration"], "\nALTER TABLE t0 ADD COLUMN late INT;\n"))
        print(f"process peak RSS: {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1e6:.0f} MB")
        db.rollback()
        db.execute(delete(Repository).where(Repository.repo_id == rid))
        db.commit()
    shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    main(int(args[0]) if args else 500)
