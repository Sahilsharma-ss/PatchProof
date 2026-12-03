"""
Large-repository check of the retrieval layer (NOT part of the pytest run; it needs a disposable database).

    DATABASE_URL=<test db> DB_SSLMODE=disable python -m tests.perf.retrieval_perf [--files 5000] [--per-file 20]

Creates one synthetic repository (default 5,000 files, 100,000 symbols, 300,000 calls) with SQL, runs every
retrieval query a few times, prints median/max latency, statement counts, and the plan summary of each
SELECT (EXPLAIN ANALYZE on a second connection), then deletes the data. Refuses to run against a database
whose name does not contain "test" or "perf".
"""
from __future__ import annotations

import argparse
import re
import statistics
import time

from sqlalchemy import event, text

import database.connection as conn
from app.retrieval import RetrievalService, authorize_repository, read_transaction
from tests.integration.retrieval.helpers import add_main_snapshot, add_repo, add_user, link

PLANS: dict[str, list[tuple[str, float, bool]]] = {}


def seed(db, files: int, per_file: int, calls_per_symbol: int):
    user = add_user(db, "perf")
    repo = add_repo(db, "perf")
    link(db, user, repo, "OWNER")
    snap = add_main_snapshot(db, repo)
    db.commit()
    p = {"r": repo.repo_id, "s": snap.snapshot_id, "n": files, "k": per_file, "c": calls_per_symbol}
    db.execute(text("""
        INSERT INTO files (repo_id, snapshot_id, file_path, file_name, extension, language, git_blob_sha, size_bytes,
                           line_count, is_test, parse_status)
        SELECT :r, :s, 'pkg' || (g % 50) || '/mod' || (g / 50) || '/file' || g || '.py', 'file' || g || '.py', 'py',
               'python', md5(g::text) || '00000000', 2000, 200, g % 10 = 0, 'PARSED'
        FROM generate_series(1, :n) g"""), p)
    db.execute(text("""
        INSERT INTO symbols (repo_id, file_id, symbol_name, qualified_name, symbol_type, start_line, end_line, is_test)
        SELECT :r, f.file_id,
               CASE WHEN k % 40 = 0 THEN 'run' ELSE 'func_' || (f.rn * 100 + k) END,
               'Cls' || f.rn || '.' || CASE WHEN k % 40 = 0 THEN 'run' ELSE 'func_' || (f.rn * 100 + k) END,
               CASE WHEN k % 10 = 0 THEN 'CLASS' ELSE 'FUNCTION' END, k * 10, k * 10 + 9, false
        FROM (SELECT file_id, row_number() OVER (ORDER BY file_path) rn FROM files WHERE repo_id = :r) f,
             generate_series(1, :k) k"""), p)
    db.execute(text("""
        INSERT INTO function_calls (repo_id, source_file_id, source_symbol_id, called_name, receiver, call_kind,
                                    line_number, resolution)
        SELECT :r, s.file_id, s.symbol_id, CASE WHEN c = 1 THEN 'run' ELSE 'helper_' || (abs(hashtext(s.symbol_id::text)) % 5000) END,
               NULL, 'NAME', s.start_line + c, 'PENDING'
        FROM symbols s, generate_series(1, :c) c WHERE s.repo_id = :r"""), p)
    db.commit()
    db.execute(text("ANALYZE files; ANALYZE symbols; ANALYZE function_calls;"))
    db.commit()
    return user, repo


def attach_explainer(engine, label_box):
    raw = engine.raw_connection()
    raw.autocommit = True

    @event.listens_for(engine, "before_cursor_execute")
    def explain(conn_, cursor, statement, parameters, context, executemany):
        if not statement.lstrip().upper().startswith("SELECT") or label_box[0] is None:
            return
        try:
            cur = raw.cursor()
            cur.execute("EXPLAIN (ANALYZE, FORMAT TEXT) " + statement, parameters)
            plan = "\n".join(r[0] for r in cur.fetchall())
            cur.close()
        except Exception as exc:                         # parameter styles can differ; plans are best-effort
            plan = f"(explain failed: {exc})"
        ms = re.search(r"Execution Time: ([0-9.]+) ms", plan)
        seq = bool(re.search(r"Seq Scan on (files|symbols|function_calls)", plan))
        PLANS.setdefault(label_box[0], []).append((statement[:70].replace("\n", " "),
                                                   float(ms.group(1)) if ms else -1.0, seq))
    return explain


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--files", type=int, default=5000)
    ap.add_argument("--per-file", type=int, default=20)
    ap.add_argument("--calls", type=int, default=3)
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args()
    name = conn.engine.url.database or ""
    if "test" not in name and "perf" not in name:
        raise SystemExit(f"refusing to run against database {name!r}")

    with conn.SessionLocal() as db:
        db.info["created_repos"] = []
        t0 = time.time()
        user, repo = seed(db, a.files, a.per_file, a.calls)
        print(f"seeded {a.files} files / {a.files * a.per_file} symbols / {a.files * a.per_file * a.calls} calls "
              f"in {time.time() - t0:.1f}s")
        gid = repo.github_repo_id
        sample_sym = db.execute(text("SELECT symbol_id::text, file_id FROM symbols WHERE repo_id=:r AND symbol_name='func_105' LIMIT 1"),
                                {"r": repo.repo_id}).first()
        sample_path = db.execute(text("SELECT file_path FROM files WHERE repo_id=:r AND file_id=:f"),
                                 {"r": repo.repo_id, "f": sample_sym[1]}).scalar()

        cases = {
            "summary": lambda s: s.get_repository_summary(),
            "snapshot": lambda s: s.get_snapshot_info(),
            "scans": lambda s: s.list_scans(),
            "parse_problems": lambda s: s.list_parse_problems(),
            "tree_root": lambda s: s.get_directory(""),
            "tree_dir": lambda s: s.get_directory("pkg7"),
            "files_page": lambda s: s.list_files(),
            "files_deep_offset": lambda s: s.list_files(offset=4800),
            "files_q": lambda s: s.list_files(q="mod42"),
            "files_prefix": lambda s: s.list_files(path_prefix="pkg7/mod57"),
            "file_detail": lambda s: s.get_file(sample_path),
            "file_outline": lambda s: s.list_file_symbols(sample_path),
            "file_outline_tree": lambda s: s.list_file_symbols(sample_path, tree=True),
            "symbol_detail": lambda s: s.get_symbol(sample_sym[0]),
            "symbol_by_name": lambda s: s.get_symbol_by_name(sample_path, s_q[0]),
            "search_exact": lambda s: s.search_symbols("func_105", mode="exact"),
            "search_prefix": lambda s: s.search_symbols("func_10", mode="prefix"),
            "search_substring": lambda s: s.search_symbols("unc_10", mode="substring"),
            "search_fuzzy": lambda s: s.search_symbols("fnc_105", mode="fuzzy"),
            "search_auto_common": lambda s: s.search_symbols("run"),
            "search_auto_miss": lambda s: s.search_symbols("zzzzqqqq"),
            "symbol_calls": lambda s: s.list_symbol_calls(sample_sym[0]),
            "file_calls": lambda s: s.list_file_calls(sample_path),
            "file_imports": lambda s: s.list_file_imports(sample_path),
            "call_sites_common": lambda s: s.find_call_sites_by_name("run"),
            "call_sites_rare": lambda s: s.find_call_sites_by_name("helper_42"),
        }
        s_q = [db.execute(text("SELECT qualified_name FROM symbols WHERE symbol_id::text=:i"), {"i": sample_sym[0]}).scalar()]

        label = [None]
        attach_explainer(conn.engine, label)
        rows, counts = [], {}
        for name_, fn in cases.items():
            times = []
            for i in range(4):
                label[0] = name_ if i == 3 else None             # explain only the last (warm) run
                n = [0]
                ev = lambda *x, **k: n.__setitem__(0, n[0] + 1)  # noqa: E731
                event.listen(conn.engine, "before_cursor_execute", ev)
                t = time.perf_counter()
                with read_transaction(db):
                    svc = RetrievalService(db, authorize_repository(db, user, gid))
                    try:
                        fn(svc)
                    except Exception as exc:
                        print(f"  {name_}: {type(exc).__name__}: {exc}")
                        break
                times.append((time.perf_counter() - t) * 1000)
                event.remove(conn.engine, "before_cursor_execute", ev)
            else:
                counts[name_] = n[0]
                rows.append((name_, statistics.median(times), max(times)))
            label[0] = None

        print(f"\n{'case':22} {'median ms':>10} {'max ms':>9} {'stmts':>6}  slowest SELECT (explain ms)  seq-scan?")
        for name_, med, mx in rows:
            plans = PLANS.get(name_, [])
            slow = max(plans, key=lambda p: p[1]) if plans else ("", -1, False)
            seq = any(p[2] for p in plans)
            print(f"{name_:22} {med:10.1f} {mx:9.1f} {counts.get(name_, 0) - 0:6}  {slow[1]:8.1f}  {'SEQ' if seq else '-'}  {slow[0][:48]}")

        if not a.keep:
            db.rollback()
            from tests.integration.retrieval.helpers import delete_users
            delete_users(db, [user])
            db.execute(text("DELETE FROM repositories WHERE repo_id=:r"), {"r": repo.repo_id})
            db.commit()


if __name__ == "__main__":
    main()
