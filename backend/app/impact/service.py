"""
Impact runs: prepare on the graph as it is BEFORE a change, classify the symbol delta once the change is applied, propagate,
store. Everything lands in `impact_runs` / `impact_nodes`; no fact table is ever written (docs/23, section 6).

Why the old graph: the apply replaces the facts of the changed files (new rows, new ids), so the callers of a symbol that
was removed or whose contract changed can only be listed from the state before. References that appear because of the
change belong to changed files, whose own symbols are seeds, or are unlinked references matched by name (uncertain).
"""
from __future__ import annotations

import logging
import subprocess
import uuid
from pathlib import Path
from dataclasses import asdict, dataclass

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from database.models import ImpactNode, ImpactRun

from .delta import FileFp, classify, fingerprints, seeds_for
from .graph import DbGraph
from .propagate import Budgets, Result, Rules, Seed, State, propagate
from .semantic import semantic_hash

logger = logging.getLogger("patchproof.impact")
ANALYSIS_VERSION = 1


@dataclass
class Prepared:
    repo_id: uuid.UUID
    snapshot_id: uuid.UUID
    generation: int | None
    paths: list[str]
    graph: DbGraph
    old: dict[str, FileFp]
    workspace: Path | None = None           # a git checkout that holds the old and the new blobs (for semantic hashes)
    pruned: list = None                     # files dropped from the analysis because they are semantically unchanged


def tables_exist(db: Session) -> bool:
    return bool(db.scalar(text("SELECT to_regclass('public.impact_runs') IS NOT NULL AND to_regclass('public.impact_nodes') IS NOT NULL")))


def prepare(db: Session, repo_id, snapshot_id, paths: list[str], *, generation: int | None = None,
            workspace: Path | None = None) -> Prepared | None:
    """Capture the graph and the fingerprints of `paths` as of now. None when impact storage is not available."""
    if not paths or not tables_exist(db):
        return None
    graph = DbGraph(db, repo_id, snapshot_id)
    old = fingerprints(db, repo_id, snapshot_id, paths)
    return Prepared(repo_id, snapshot_id, generation, sorted(paths), graph, old, workspace)


def _blob(workspace: Path | None, sha: str | None) -> bytes | None:
    if workspace is None or not sha:
        return None
    r = subprocess.run(["git", "-C", str(workspace), "cat-file", "blob", sha], capture_output=True)
    return r.stdout if r.returncode == 0 else None


def semantically_equal_files(prep: Prepared, new: dict[str, FileFp]) -> list[str]:
    """Paths whose old and new versions are provably equal up to comments and formatting (see semantic.py)."""
    out = []
    for path in prep.paths:
        o, n = prep.old.get(path), new.get(path)
        if o is None or n is None or o.blob == n.blob or o.language != n.language:
            continue
        a, b = _blob(prep.workspace, o.blob), _blob(prep.workspace, n.blob)
        if a is None or b is None:
            continue
        ha, hb = semantic_hash(path, o.language, a), semantic_hash(path, n.language, b)
        if ha is not None and ha == hb:
            out.append(path)
    return out


def analyze(prep: Prepared, new: dict[str, FileFp], *, rules: Rules = Rules(), budgets: Budgets = Budgets()):
    equal = set(semantically_equal_files(prep, new))
    prep.pruned = sorted(equal)
    changes = [c for c in classify(prep.old, new, prep.paths) if c.path not in equal]
    seeds = seeds_for(changes, old_file_node={p: str(f.file_id) for p, f in prep.old.items()})
    return changes, seeds, propagate(prep.graph, seeds, rules=rules, budgets=budgets)


def _ref(node) -> str:
    return f"{node[0]}:{node[1]}"


def store(db: Session, prep: Prepared, seeds: list[Seed], result: Result, *, kind: str, snapshot_id=None, generation=None,
          base_commit_sha=None, head_commit_sha=None, pr_number=None, budgets: Budgets = Budgets(),
          status: str = "COMPLETED", error: str | None = None) -> uuid.UUID:
    run = ImpactRun(repo_id=prep.repo_id, kind=kind, snapshot_id=snapshot_id, generation=generation,
                    base_commit_sha=base_commit_sha, head_commit_sha=head_commit_sha, pr_number=pr_number,
                    analysis_version=ANALYSIS_VERSION, status=status, truncated=result.truncated,
                    budgets={**asdict(budgets), "semantic_equal_files": list(prep.pruned or [])},
                    seed_count=len({(s.node, s.channel) for s in seeds}), error=error, finished_at=func.now())
    db.add(run)
    db.flush()
    seeded = {(s.node, s.channel) for s in seeds}
    rows = []
    for (node, channel), imp in sorted(result.best().items(), key=lambda kv: (kv[1].distance, kv[0])):
        d = prep.graph.describe(node)
        rows.append(ImpactNode(run_id=run.run_id, node_ref=_ref(node), channel=channel, state=imp.state.name,
                               is_seed=(node, channel) in seeded, reason=(imp.reason or "")[:500], via=imp.via,
                               origin_ref=_ref(imp.origin) if imp.origin else None, distance=imp.distance,
                               truncated=imp.truncated, **d))
    db.add_all(rows)
    run.node_count = len(rows)
    db.flush()
    return run.run_id


def run_for_change(session_factory, prep: Prepared, new_snapshot_id, *, kind: str = "COMMIT", generation=None,
                   base_commit_sha=None, head_commit_sha=None, pr_number=None, own_rows_only: bool = False,
                   rules: Rules = Rules(), budgets: Budgets = Budgets()) -> uuid.UUID | None:
    """After the change is applied: fingerprint the new rows, analyse, store. Never raises (impact must not break indexing)."""
    try:
        with session_factory() as db:
            new = fingerprints(db, prep.repo_id, new_snapshot_id, prep.paths, own_rows_only=own_rows_only)
            changes, seeds, result = analyze(prep, new, rules=rules, budgets=budgets)
            run_id = store(db, prep, seeds, result, kind=kind, snapshot_id=new_snapshot_id, generation=generation,
                           base_commit_sha=base_commit_sha, head_commit_sha=head_commit_sha, pr_number=pr_number,
                           budgets=budgets)
            db.commit()
            return run_id
    except Exception:                                           # noqa: BLE001
        logger.exception("impact analysis failed for repository %s (indexing is unaffected)", prep.repo_id)
        return None


# ---- reading ---------------------------------------------------------------------------------------------------------

def list_runs(db: Session, repo_id, *, limit: int = 20) -> list[ImpactRun]:
    return list(db.scalars(select(ImpactRun).where(ImpactRun.repo_id == repo_id)
                           .order_by(ImpactRun.started_at.desc()).limit(min(max(limit, 1), 100))))


def get_run(db: Session, repo_id, run_id) -> ImpactRun | None:
    return db.scalar(select(ImpactRun).where(ImpactRun.repo_id == repo_id, ImpactRun.run_id == run_id))


def run_nodes(db: Session, run_id, *, state: str | None = None, channel: str | None = None, limit: int = 200,
              offset: int = 0) -> list[ImpactNode]:
    q = select(ImpactNode).where(ImpactNode.run_id == run_id)
    if state:
        q = q.where(ImpactNode.state == state)
    if channel:
        q = q.where(ImpactNode.channel == channel)
    return list(db.scalars(q.order_by(ImpactNode.distance, ImpactNode.node_ref, ImpactNode.channel)
                           .limit(min(max(limit, 1), 1000)).offset(max(offset, 0))))
