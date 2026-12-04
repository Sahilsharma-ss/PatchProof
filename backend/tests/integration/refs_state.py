"""
Shared helpers for the differential tests of entity-reference resolution (HTML, CSS, SQL, cross-language): the stored
state of a repository (references with their results, STYLES edges, file statuses) in a form that does not depend on
generated ids, plus the "incremental == fresh full resolution" comparison.
"""
from __future__ import annotations

from sqlalchemy import select, text

from app.resolution.service import ChangeSet, resolve_incremental, resolve_snapshot
from database.models import EntityReference, File

from .test_resolution_incremental import write_tree
from .test_schema_v2 import make_main, scan


def stored_refs_state(db, repo) -> dict:
    def sym_key(symbol_id):
        r = db.execute(text("SELECT f.file_path, s.qualified_name, s.start_line FROM symbols s JOIN files f ON f.file_id = s.file_id "
                            "WHERE s.symbol_id = :i"), {"i": symbol_id}).one()
        return tuple(r)

    def file_path(file_id):
        return db.scalar(select(File.file_path).where(File.file_id == file_id)) if file_id else None

    def cands(ref_id):
        out = []
        for row in db.execute(text("SELECT candidate_file_id, candidate_symbol_id FROM reference_candidates WHERE ref_id = :i"),
                              {"i": ref_id}):
            out.append(("file", file_path(row[0])) if row[0] else ("sym", *sym_key(row[1])))
        return sorted(out, key=str)

    state: dict = {"files": dict(db.execute(select(File.file_path, File.parse_status).where(File.repo_id == repo)).all())}
    rows = {}
    counts: dict = {}
    for e, path in db.execute(select(EntityReference, File.file_path).join(File, File.file_id == EntityReference.file_id)
                              .where(EntityReference.repo_id == repo)):
        base = (path, e.line_number, e.ref_kind, e.ref_name, e.qualifier)
        n = counts[base] = counts.get(base, -1) + 1
        rows[base + (n,)] = (e.resolution, e.resolution_method, e.reason_code, e.candidate_count, e.resolver_version,
                             e.evidence, file_path(e.target_file_id), sym_key(e.target_symbol_id) if e.target_symbol_id else None,
                             cands(e.ref_id))
    state["refs"] = rows
    state["edges"] = sorted(
        (r[0], sym_key(r[1]), sym_key(r[2]), r[3], r[4], str(r[5]), r[6], r[7])
        for r in db.execute(text("SELECT relationship_type, source_symbol_id, target_symbol_id, resolution, resolution_method, "
                                 "evidence, line_number, resolver_version FROM relationships WHERE repo_id = :r "
                                 "AND relationship_type = 'STYLES'"), {"r": repo}))
    return state


def diff_refs_states(a: dict, b: dict) -> list[str]:
    out = []
    for section in ("files", "edges"):
        if a[section] != b[section]:
            out.append(f"{section}: {a[section]!r} != {b[section]!r}")
    for key in sorted(set(a["refs"]) | set(b["refs"]), key=str):
        if a["refs"].get(key) != b["refs"].get(key):
            out.append(f"ref {key}:\n   incremental {a['refs'].get(key)}\n   scratch     {b['refs'].get(key)}")
    return out


def fresh_full_refs_state(db, make_repo, root):
    repo = make_repo()
    snap = make_main(db, repo)
    scan(db, repo, snap.snapshot_id, root)
    resolve_snapshot(db, repo, snap.snapshot_id)
    db.flush()
    return stored_refs_state(db, repo)


def step_incremental_refs(db, repo, snap, root):
    stats = scan(db, repo, snap.snapshot_id, root)
    changes = ChangeSet({fid for fid, _ in stats.changed}, bool(stats.added or stats.deleted))
    out = resolve_incremental(db, repo, snap.snapshot_id, changes=changes)
    db.flush()
    return stats, out


def differential(db, make_repo, tmp_path, base: dict, edit, seed: int, steps: int = 6):
    """Random edit sequences: `edit(rng, current)` mutates `current` (path -> text | None) and returns a description."""
    import random
    rng = random.Random(seed)
    root = tmp_path / "tree"
    current = dict(base)
    write_tree(root, current)
    repo = make_repo()
    snap = make_main(db, repo)
    step_incremental_refs(db, repo, snap, root)
    assert diff_refs_states(stored_refs_state(db, repo), fresh_full_refs_state(db, make_repo, root)) == []
    for step in range(steps):
        what = edit(rng, current)
        write_tree(root, current)
        step_incremental_refs(db, repo, snap, root)
        problems = diff_refs_states(stored_refs_state(db, repo), fresh_full_refs_state(db, make_repo, root))
        assert problems == [], f"seed {seed} step {step} after {what}:\n" + "\n".join(problems[:6])
