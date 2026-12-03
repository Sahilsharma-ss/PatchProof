"""
READ-ONLY validation of the retrieval layer against the database named by DATABASE_URL (e.g. Supabase).

    python -m scripts.live_retrieval_check [--repo owner/name ...]

Every statement runs inside a REPEATABLE READ, READ ONLY transaction that is rolled back; the script never
commits, never writes, never creates sessions and never runs a scan. Git is only read (cat-file / for-each-ref).
It prints counts and identifiers, never credentials, tokens or connection strings.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
import uuid

from sqlalchemy import func, select, text

import database.connection as conn
from app.retrieval import (InvalidArgument, NotFound, RetrievalError, RetrievalService, authorize_repository,
                           begin_read_transaction, system_access)
from app.services import git_workspace
from database.models.file import File
from database.models.function_call import FunctionCall
from database.models.import_model import Import
from database.models.repository import Repository
from database.models.snapshot import Scan, Snapshot
from database.models.symbol import Symbol

problems: list[str] = []


def check(ok: bool, label: str, detail: str = "") -> None:
    print(f"  [{'ok' if ok else 'FAIL'}] {label}{(' - ' + detail) if detail else ''}")
    if not ok:
        problems.append(label)


def environment(db) -> None:
    print("== environment")
    one = lambda q: db.execute(text(q)).scalar()  # noqa: E731
    print("  server_version:", one("SHOW server_version"))
    print("  database collation:", one("SELECT datcollate FROM pg_database WHERE datname = current_database()"))
    print("  statement_timeout (session default):", one("SHOW statement_timeout"))
    print("  extensions:", sorted(r[0] for r in db.execute(text("SELECT extname FROM pg_extension"))))
    check(one("SELECT count(*) FROM pg_extension WHERE extname='pg_trgm'") == 1, "pg_trgm installed")
    ver = one("SELECT version_num FROM alembic_version")
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    heads = ScriptDirectory.from_config(Config("alembic.ini")).get_heads()
    check([ver] == heads, "database is at the migration head", f"db={ver} heads={heads}")
    for table, cols in {
        "files": ["git_blob_sha", "parse_status", "snapshot_id"], "symbols": ["decorated_start_line", "parser_symbol_id"],
        "function_calls": ["resolution", "extra"], "snapshots": ["kind", "status", "base_snapshot_id"],
        "scans": ["scan_type", "status", "to_commit_sha"],
    }.items():
        have = {r[0] for r in db.execute(text("SELECT column_name FROM information_schema.columns WHERE table_name=:t"), {"t": table})}
        check(set(cols) <= have, f"{table} has required columns", ",".join(sorted(set(cols) - have)))
    ck = one("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname='files_parse_status_check'")
    check(ck is not None and "PARTIAL" in ck, "files_parse_status_check allows PARTIAL")


def pins(repo: Repository, snap: Snapshot) -> None:
    path = git_workspace.repo_path(repo.full_name)
    if not (path / ".git").exists():
        print(f"  clone: MISSING on this machine ({repo.full_name})")
        return
    refs = subprocess.run(["git", "-C", str(path), "for-each-ref", "refs/patchproof/indexed", "--format=%(refname)"],
                          capture_output=True, text=True).stdout.split()
    sha = snap.commit_sha
    has = subprocess.run(["git", "-C", str(path), "cat-file", "-e", f"{sha}^{{commit}}"], capture_output=True).returncode == 0
    pinned = f"refs/patchproof/indexed/{sha}" in refs
    print(f"  clone present; pinned refs: {len(refs)}; indexed commit {sha[:8]} present={has} pinned={pinned}")
    if has and not pinned:
        print("  LEGACY: indexed before pinning existed; commit is readable but not protected from upstream rewrites")


def validate_repo(db, repo: Repository) -> None:
    print(f"== {repo.full_name} (github id {repo.github_repo_id})")
    begin_read_transaction(db)
    access = system_access(db, repo.repo_id, reason="live read-only validation")
    svc = RetrievalService(db, access)

    snap = db.scalar(select(Snapshot).where(Snapshot.repo_id == repo.repo_id, Snapshot.kind == "MAIN"))
    if snap is None or snap.status != "READY":
        print("  no READY MAIN snapshot; skipping data checks:", snap.status if snap else "none")
        s = svc.get_repository_summary()
        check(s.data.snapshot_state in ("NOT_STARTED", snap.status if snap else ""), "summary tolerates missing snapshot")
        return

    t = time.perf_counter()
    summary = svc.get_repository_summary()
    c = summary.data.counts
    print(f"  summary: {c.files_total} files, {c.symbols_total} symbols, {c.calls_total} calls, "
          f"{c.imports_total} imports ({(time.perf_counter() - t) * 1000:.0f} ms)")
    sid = snap.snapshot_id
    q = lambda stmt: db.scalar(stmt)  # noqa: E731
    in_snap = File.snapshot_id == sid
    check(c.files_total == q(select(func.count()).select_from(File).where(File.repo_id == repo.repo_id, in_snap)), "file count matches stored rows")
    check(c.symbols_total == q(select(func.count()).select_from(Symbol).join(File, (File.repo_id == Symbol.repo_id) & (File.file_id == Symbol.file_id)).where(File.repo_id == repo.repo_id, in_snap)), "symbol count matches stored rows")
    check(c.calls_total == q(select(func.count()).select_from(FunctionCall).join(File, (File.repo_id == FunctionCall.repo_id) & (File.file_id == FunctionCall.source_file_id)).where(File.repo_id == repo.repo_id, in_snap)), "call count matches stored rows")
    check(c.imports_total == q(select(func.count()).select_from(Import).join(File, (File.repo_id == Import.repo_id) & (File.file_id == Import.file_id)).where(File.repo_id == repo.repo_id, in_snap)), "import count matches stored rows")
    print("  by parse status:", dict(c.files_by_parse_status), "| calls by resolution:", dict(c.calls_by_resolution))

    info = svc.get_snapshot_info(check_source=True)
    print(f"  snapshot {info.data.status} commit {str(info.data.commit_sha)[:8]} branch {info.data.branch_name}; source probe: {info.data.source.model_dump()}")
    check(info.data.commit_sha == snap.commit_sha, "snapshot commit matches")
    pins(repo, snap)

    scans = svc.list_scans(limit=200)
    check(len(scans.data) == q(select(func.count()).select_from(Scan).where(Scan.repo_id == repo.repo_id)) or scans.page.has_more, "scan history count matches")
    print(f"  scans: {[(s.scan_type, s.status) for s in scans.data[:5]]}")
    if scans.data:
        d = svc.get_scan(scans.data[0].scan_id)
        print("  latest scan detail ok:", d.data.scan.status, "| current problem counts:", d.data.current_problem_counts)

    problems_page = svc.list_parse_problems(limit=200)
    stored = q(select(func.count()).select_from(File).where(File.repo_id == repo.repo_id, in_snap, File.parse_status.in_(("PARTIAL", "FAILED"))))
    check(len(problems_page.data) == stored or problems_page.page.has_more, "parse problems match stored PARTIAL+FAILED", f"{len(problems_page.data)} vs {stored}")

    tree = svc.get_directory("")
    top = tree.data
    print(f"  tree root: {len(top.directories)} dirs, {len(top.files)} files")
    check(sum(d.file_count for d in top.directories) + len(top.files) == c.files_total or tree.page.has_more, "tree root file counts add up")
    files = svc.list_files(limit=200)
    check(files.page.returned == len(files.data), "file listing page")

    row = db.execute(select(File.file_path, File.language).join(Symbol, (Symbol.repo_id == File.repo_id) & (Symbol.file_id == File.file_id))
                     .where(File.repo_id == repo.repo_id, in_snap).group_by(File.file_path, File.language)
                     .order_by(func.count().desc()).limit(1)).first()
    if row is None:
        print("  no file with symbols; skipping symbol checks")
        return
    path = row[0]
    detail = svc.get_file(path).data
    outline = svc.list_file_symbols(path).data
    check(outline.returned == detail.symbol_count or outline.truncated, "outline matches file symbol_count", path)
    tree_outline = svc.list_file_symbols(path, tree=True).data
    print(f"  file {path}: {detail.symbol_count} symbols, {detail.call_count} calls, {detail.import_count} imports, parse={detail.parse.status}")
    sym = outline.symbols[0]
    sd = svc.get_symbol(sym.symbol_id, include=("children", "variables")).data
    check(sd.qualified_name == sym.qualified_name, "symbol detail matches outline")
    calls = svc.list_file_calls(path, limit=200)
    check(all(x.reference_kind == "RAW" for x in calls.data), "calls are labelled RAW")
    check(all((not x.resolved) or x.target_symbol_id for x in calls.data), "resolved calls always carry a target")
    imports = svc.list_file_imports(path, limit=200)
    check(imports.page.returned == len(imports.data), "imports page")
    found = svc.search_symbols(sym.name, limit=20)
    check(any(s.symbol_id == sym.symbol_id for s in found.data), "search finds the symbol by name")
    cs = svc.find_call_sites_by_name(calls.data[0].called_name, limit=20) if calls.data else None
    if cs is not None:
        check(cs.data.match_basis == "NAME_ONLY" and all(x.reference_kind == "RAW" for x in cs.data.sites), "call sites are NAME_ONLY and RAW")
    try:
        src = svc.get_file_source(path, start_line=1, end_line=40)
        d = src.data
        print(f"  source: lines {d.start_line}-{d.end_line}/{d.total_lines} integrity={d.integrity} lossy={d.decoding_lossy} commit={d.commit_sha[:8]}")
        check(d.commit_sha == snap.commit_sha, "source commit equals snapshot commit")
        ss = svc.get_symbol_source(sym.symbol_id, context_lines=2).data
        print(f"  symbol source: {ss.start_line}-{ss.end_line} integrity={ss.integrity}")
    except RetrievalError as exc:
        print(f"  source unavailable (expected if the clone is not on this machine): {exc.code} {exc.details}")


def authorization(db, repos: list[Repository]) -> None:
    print("== authorization")
    begin_read_transaction(db)
    stranger = uuid.uuid4()
    for r in repos[:2]:
        try:
            authorize_repository(db, stranger, r.github_repo_id)
            check(False, "a user with no link is refused")
        except NotFound:
            check(True, "a user with no link gets NotFound", r.full_name)
    try:
        authorize_repository(db, stranger, 2**62)
        check(False, "unknown repository refused")
    except NotFound:
        check(True, "unknown repository gets NotFound")
    try:
        authorize_repository(db, stranger, -5)
    except RetrievalError:
        pass
    try:
        authorize_repository(db, stranger, "x")  # type: ignore[arg-type]
        check(False, "non-integer id refused")
    except InvalidArgument:
        check(True, "non-integer id is InvalidArgument")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", action="append")
    a = ap.parse_args()
    with conn.SessionLocal() as db:
        db.rollback()
        begin_read_transaction(db)
        environment(db)
        q = select(Repository)
        if a.repo:
            q = q.where(Repository.full_name.in_(a.repo))
        repos = list(db.scalars(q.order_by(Repository.full_name)))
        db.rollback()
        print(f"== {len(repos)} repositories in scope: {[r.full_name for r in repos]}")
        for r in repos:
            try:
                validate_repo(db, r)
            except Exception as exc:                       # keep going; report at the end
                check(False, f"{r.full_name} validation raised", f"{type(exc).__name__}: {exc}")
            finally:
                db.rollback()
        authorization(db, repos)
        db.rollback()
    print("\nRESULT:", "all checks passed" if not problems else f"{len(problems)} problem(s): {problems}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
