"""
Resolution performance on a synthetic layered Python repository (not part of the test suite; run by hand):

    DATABASE_URL_TEST=... DB_SSLMODE=disable DATABASE_URL=$DATABASE_URL_TEST python3 -m tests.perf.resolution_perf [files] [--js|--java]

Reports wall time and peak Python memory for: scan (parse + persist), full resolution, an unchanged incremental run,
a leaf edit, and a hub edit (dirty-set size included). One machine, one local PostgreSQL: indicative, not a benchmark.
Never point it at a database you care about: it creates and deletes its own repository.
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
from database.models import File, FunctionCall, Import, Repository, Snapshot, Symbol

LAYERS = 6
JS = "--js" in sys.argv
JAVA = "--java" in sys.argv
LANG, EXT = ("java", "java") if JAVA else ("javascript", "js") if JS else ("python", "py")
EDIT = ("\nclass Added { }\n" if JAVA else "\nexport function added() { return 1; }\n" if JS else "\n\ndef added():\n    return 1\n")


def generate_java(root: Path, n_files: int) -> dict[int, list[str]]:
    """The same layered shape in Java: one package per layer, a class per file importing 3 classes of the layer below."""
    per_layer = max(1, n_files // LAYERS)
    names = {l: [f"l{l}/Svc{i}" for i in range(per_layer)] for l in range(LAYERS)}
    for layer in range(LAYERS):
        (root / f"l{layer}").mkdir(parents=True, exist_ok=True)
        for i, path in enumerate(names[layer]):
            below = [(layer - 1, (i + k) % per_layer) for k in range(3)] if layer else []
            lines = [f"package l{layer};", ""] + [f"import l{bl}.Svc{bi};" for bl, bi in below]
            lines += ["", f"public class Svc{i} {{", "  private int state;", ""]
            for m in range(6):
                lines.append(f"  public int method{m}(int x) {{")
                lines.append(f"    int y = this.method{(m + 1) % 6}(x);" if m else "    int y = x;")
                for _, bi in below:
                    lines.append(f"    Svc{bi}.func{m % 3}(y);")
                    lines.append(f"    new Svc{bi}().method{m}(y);")
                lines += ["    return String.valueOf(y).length();", "  }"]
            for f in range(3):
                lines.append(f"  public static int func{f}(int x) {{ return new Svc{i}().method0(x); }}")
            lines.append("}")
            (root / f"{path}.java").write_text("\n".join(lines) + "\n")
    return names


def generate_js(root: Path, n_files: int) -> dict[int, list[str]]:
    """The same layered shape in JavaScript: ES imports of the layer below, a class per module, calls into it."""
    per_layer = max(1, n_files // LAYERS)
    names = {l: [f"l{l}_m{i}" for i in range(per_layer)] for l in range(LAYERS)}
    for layer in range(LAYERS):
        for i, name in enumerate(names[layer]):
            below = [names[layer - 1][(i + k) % per_layer] for k in range(3)] if layer else []
            lines = []
            for b in below:
                lines += [f'import * as {b} from "./{b}.js";', f'import {{ Service as {b}_svc }} from "./{b}.js";']
            lines += ["", "export class Service {", "  constructor() { this.state = {}; }"]
            for m in range(6):
                lines.append(f"  method{m}(x) {{")
                lines.append(f"    const y = this.method{(m + 1) % 6}(x);" if m else "    const y = x;")
                for b in below:
                    lines.append(f"    {b}.func{m % 3}(y);")
                    lines.append(f"    new {b}_svc().method{m}(y);")
                lines += ["    return String(y).length;", "  }"]
            lines.append("}")
            for f in range(3):
                lines += [f"export function func{f}(x) {{ return new Service().method0(x); }}"]
            (root / f"{name}.js").write_text("\n".join(lines) + "\n")
    return names


def generate(root: Path, n_files: int) -> dict[str, list[str]]:
    """Layer 0 = leaf utilities (hubs), higher layers import 3 modules of the layer below and call into them."""
    per_layer = max(1, n_files // LAYERS)
    names: dict[int, list[str]] = {l: [f"l{l}_m{i}" for i in range(per_layer)] for l in range(LAYERS)}
    for layer in range(LAYERS):
        for i, name in enumerate(names[layer]):
            lines = []
            below = [names[layer - 1][(i + k) % per_layer] for k in range(3)] if layer else []
            for b in below:
                lines.append(f"import {b}")
                lines.append(f"from {b} import Service as {b}_svc")
            lines += ["", "", f"class Service:", "    def __init__(self, other: object = None):", "        self.state = {}", ""]
            for m in range(6):
                lines.append(f"    def method{m}(self, x):")
                lines.append(f"        y = self.method{(m + 1) % 6}(x)" if m else "        y = x")
                for b in below:
                    lines.append(f"        {b}.func{m % 3}(y)")
                    lines.append(f"        {b}_svc().method{m}(y)")
                lines.append("        return len(str(y))")
                lines.append("")
            for f in range(3):
                lines += [f"def func{f}(x):", "    return Service().method0(x)", ""]
            (root / f"{name}.py").write_text("\n".join(lines))
    return {l: names[l] for l in names}


def main(n_files: int = 300) -> None:
    url = os.environ["DATABASE_URL_TEST"]
    engine = create_engine(url, connect_args={"sslmode": os.getenv("DB_SSLMODE", "require")})
    root = Path(tempfile.mkdtemp(prefix="resperf-"))
    layers = (generate_java if JAVA else generate_js if JS else generate)(root, n_files)
    with Session(engine) as db:
        n = int(uuid.uuid4().int % 10**9) * 1000
        repo = Repository(github_repo_id=n, repo_name="perf", full_name=f"perf/res-{n}", clone_url="https://example.invalid/x.git")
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

        def scan_all():
            r = persist_parse_result(db, rid, sid, ParserManager(repo_root=root).parse_repository(), root)
            db.flush()
            if "--no-analyze" not in sys.argv:
                refresh_statistics(db)                       # what a bulk scan now does (parse_stage)
            return r

        stats = timed("scan (parse + persist + analyze)", scan_all)
        counts = {m.__tablename__: db.scalar(select(func.count()).select_from(m).where(m.repo_id == rid)) for m in (File, Symbol, FunctionCall, Import)}
        print("rows:", counts)
        out = timed("full resolution", lambda: resolve_snapshot(db, rid, sid))
        db.flush()
        py = out.resolvers[LANG]
        print("  calls:", dict(py.calls), " imports:", dict(py.imports))
        out = timed("incremental, nothing changed", lambda: resolve_incremental(db, rid, sid, changes=ChangeSet(set(), False)))
        print(f"  dirty files: {out.resolvers[LANG].dirty_files}")

        def edit(path: str, extra: str):
            p = root / f"{path}.{EXT}"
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
            return out

        out = timed("incremental, leaf edit (layer 5)", lambda: edit(layers[LAYERS - 1][0], EDIT))
        print(f"  dirty files: {out.resolvers[LANG].dirty_files} of {out.resolvers[LANG].files}")
        out = timed("incremental, hub edit (layer 0)", lambda: edit(layers[0][0], EDIT))
        print(f"  dirty files: {out.resolvers[LANG].dirty_files} of {out.resolvers[LANG].files}")
        print(f"process peak RSS: {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1e6:.0f} MB")
        db.rollback()
        db.execute(delete(Repository).where(Repository.repo_id == rid))
        db.commit()
    shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    main(int([a for a in sys.argv[1:] if not a.startswith('--')][0]) if [a for a in sys.argv[1:] if not a.startswith('--')] else 300)
