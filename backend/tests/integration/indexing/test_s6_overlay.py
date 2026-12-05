"""S6: PR overlay. Layered view == fresh full index of the PR tree; MAIN rows never change; staleness; lifecycle."""
import hashlib
import os
import shutil
import textwrap
import threading
import time

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.indexing import overlay, queue
from app.indexing.canonical import _QUERIES, diff_dumps, dump_snapshot
from database.models import Snapshot

from .edits import Project
from .harness import commit_all, engine_index, fresh_dump, init_git, main_snapshot
from tests.integration.conftest import SAMPLE_TREE

SEEDS = int(os.getenv("DIFF_SEEDS", "6"))
STEPS = int(os.getenv("DIFF_STEPS", "4"))


def write(root, files):
    for rel, code in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(code))


def make_tree(path, files):
    init_git(path)
    write(path, files)
    commit_all(path)
    return path


def clone_tree(src, dst):
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns(".git"))
    init_git(dst)
    commit_all(dst)
    return dst


@pytest.fixture()
def repo(db, make_repo):
    rid = make_repo()
    db.commit()
    return rid


@pytest.fixture()
def sf(engine):
    return lambda: Session(engine)


def main_checksum(db, repo):
    """Exact (not normalised) content of every stored fact of MAIN, ids and timestamps included."""
    db.rollback()
    sid = main_snapshot(db, repo)
    h = hashlib.md5()
    for table, q in sorted(_QUERIES.items()):
        rows = sorted(str(r[0]) for r in db.execute(text(q.replace("SELECT to_jsonb(t)", "SELECT to_jsonb(t)::text")), {"r": repo, "s": sid}))
        h.update(table.encode())
        h.update("\n".join(rows).encode())
    return h.hexdigest()


def build(db, sf, repo, pr_root, number=1, **kw):
    db.commit()
    sha = "b" * 40
    return overlay.build_overlay(repo, pr_number=number, workspace=pr_root, head_sha=sha, session_factory=sf, **kw)


def pr_snapshot(db, repo, number=1):
    db.rollback()
    return db.scalar(select(Snapshot.snapshot_id).where(Snapshot.repo_id == repo, Snapshot.kind == "PR", Snapshot.pr_number == number))


def assert_layer_equals_fresh(db, make_repo, repo, pr_root, number=1, label=""):
    got = dump_snapshot(db, repo, pr_snapshot(db, repo, number), layered=True)
    want = fresh_dump(db, make_repo, pr_root)
    diff = diff_dumps(got, want)
    assert not diff, f"layered view != fresh full index of the PR tree {label}\n" + "\n".join(diff)


@pytest.fixture()
def indexed(db, engine, repo, tmp_path):
    main = make_tree(tmp_path / "main", SAMPLE_TREE)
    engine_index(db, engine, repo, main)
    return main


# ---------------------------------------------------------------- differential

def test_pr_that_changes_nothing_is_empty_and_equals_main(db, engine, make_repo, repo, sf, indexed, tmp_path):
    out = build(db, sf, repo, clone_tree(indexed, tmp_path / "pr"))
    assert (out.added, out.modified, out.deleted, out.resolution_overrides, out.edge_overrides) == (0, 0, 0, 0, 0)
    assert_layer_equals_fresh(db, make_repo, repo, tmp_path / "pr")


@pytest.mark.parametrize("seed", range(SEEDS))
def test_random_pr_equals_fresh_index_of_its_tree(db, engine, make_repo, repo, sf, tmp_path, seed):
    proj = Project(seed)
    main = tmp_path / "main"
    init_git(main)
    proj.write(main)
    commit_all(main)
    engine_index(db, engine, repo, main)
    before = main_checksum(db, repo)
    for step in range(STEPS):
        for _ in range(1 + step):
            proj.step()
        pr = tmp_path / f"pr{step}"
        init_git(pr)
        proj.write(pr)
        commit_all(pr)
        build(db, sf, repo, pr, number=7)                       # rebuilds the same PR number each time
        assert_layer_equals_fresh(db, make_repo, repo, pr, number=7, label=f"seed={seed} step={step}")
        assert main_checksum(db, repo) == before, "MAIN's rows changed while a pull request layer was built"
        shutil.rmtree(pr)


# ---------------------------------------------------------------- correction 2: unchanged files resolve differently

def test_deleting_an_imported_module_changes_how_an_unchanged_file_resolves(db, engine, make_repo, repo, sf, indexed, tmp_path):
    pr = clone_tree(indexed, tmp_path / "pr")
    (pr / "pricing.py").unlink()
    commit_all(pr)
    out = build(db, sf, repo, pr)
    assert out.deleted == 1 and out.resolution_overrides > 0       # checkout.py is untouched but its import/call now fail
    assert_layer_equals_fresh(db, make_repo, repo, pr)


def test_a_same_named_function_added_by_the_pr_does_not_disturb_an_import_bound_call(db, engine, make_repo, repo, sf, indexed, tmp_path):
    pr = clone_tree(indexed, tmp_path / "pr")
    write(pr, {"other.py": "def apply_discount(price, pct):\n    return price\n"})
    commit_all(pr)
    before = main_checksum(db, repo)
    out = build(db, sf, repo, pr)
    assert out.added == 1
    assert_layer_equals_fresh(db, make_repo, repo, pr)
    assert main_checksum(db, repo) == before


def test_modifying_the_library_retargets_calls_in_unchanged_files(db, engine, make_repo, repo, sf, indexed, tmp_path):
    pr = clone_tree(indexed, tmp_path / "pr")
    write(pr, {"pricing.py": "def apply_discount_v2(price, pct):\n    return price\n"})   # the called function disappears
    commit_all(pr)
    out = build(db, sf, repo, pr)
    assert out.modified == 1 and out.resolution_overrides > 0
    assert_layer_equals_fresh(db, make_repo, repo, pr)


def test_hierarchy_edges_of_unchanged_classes_follow_the_pr(db, engine, make_repo, repo, sf, tmp_path):
    main = make_tree(tmp_path / "main", {"base.py": "class Base:\n    def run(self):\n        return 1\n",
                                         "child.py": "from base import Base\n\nclass Child(Base):\n    def run(self):\n        return 2\n"})
    engine_index(db, engine, repo, main)
    pr = clone_tree(main, tmp_path / "pr")
    write(pr, {"base.py": "class Other:\n    pass\n"})                 # Base vanishes: Child no longer inherits anything
    commit_all(pr)
    out = build(db, sf, repo, pr)
    assert out.edge_overrides > 0
    assert_layer_equals_fresh(db, make_repo, repo, pr)


def test_non_utf8_and_syntax_broken_pr_files_still_layer_consistently(db, engine, make_repo, repo, sf, indexed, tmp_path):
    pr = clone_tree(indexed, tmp_path / "pr")
    write(pr, {"checkout.py": "def broken(:\n    pass\n"})
    commit_all(pr)
    build(db, sf, repo, pr)
    assert_layer_equals_fresh(db, make_repo, repo, pr)


# ---------------------------------------------------------------- correction 3: base consistency

def advance_main(db, engine, repo, main, extra="def extra():\n    return 1\n"):
    write(main, {"extra.py": extra})
    commit_all(main)
    engine_index(db, engine, repo, main)


def test_overlay_goes_stale_when_main_advances_and_is_rebuilt_current(db, engine, make_repo, repo, sf, indexed, tmp_path):
    pr = clone_tree(indexed, tmp_path / "pr")
    write(pr, {"checkout.py": SAMPLE_TREE["checkout.py"] + "\ndef more():\n    return 1\n"})
    commit_all(pr)
    build(db, sf, repo, pr)
    pid = pr_snapshot(db, repo)
    assert overlay.is_current(db, pid)
    overlay.require_current(db, pid)

    advance_main(db, engine, repo, indexed)
    db.rollback()
    assert not overlay.is_current(db, pid)
    with pytest.raises(overlay.StaleOverlay):
        overlay.require_current(db, pid)
    assert overlay.stale_overlays(db, repo) == [(1, "b" * 40)]
    assert overlay.requeue_stale_overlays(sf, repo) == 1
    job = db.execute(text("SELECT kind, lane, payload FROM index_jobs WHERE repo_id = :r AND kind = 'PR_OVERLAY'"), {"r": repo}).one()
    assert job.lane == "PR:1" and job.payload["pr_number"] == 1

    # the PR tree on top of the new MAIN: the base's new file is part of the PR's effective tree
    write(pr, {"extra.py": "def extra():\n    return 1\n"})
    commit_all(pr)
    build(db, sf, repo, pr)
    pid2 = pr_snapshot(db, repo)
    assert overlay.is_current(db, pid2)
    assert_layer_equals_fresh(db, make_repo, repo, pr)


def test_engine_publication_requeues_stale_overlays_automatically(db, engine, repo, sf, indexed, tmp_path):
    pr = clone_tree(indexed, tmp_path / "pr")
    write(pr, {"checkout.py": SAMPLE_TREE["checkout.py"] + "\ndef more():\n    return 1\n"})
    commit_all(pr)
    build(db, sf, repo, pr)
    advance_main(db, engine, repo, indexed)
    n = db.execute(text("SELECT count(*) FROM index_jobs WHERE repo_id = :r AND kind = 'PR_OVERLAY' AND status = 'QUEUED'"),
                   {"r": repo}).scalar()
    assert n == 1


def test_build_refuses_when_main_moves_during_the_build_and_leaves_no_pr_snapshot(db, engine, repo, sf, indexed, tmp_path, monkeypatch):
    pr = clone_tree(indexed, tmp_path / "pr")
    write(pr, {"checkout.py": SAMPLE_TREE["checkout.py"] + "\ndef more():\n    return 1\n"})
    commit_all(pr)
    real = overlay.build_plan

    def plan_then_main_moves(*a, **kw):
        plan = real(*a, **kw)
        with Session(engine) as other:                            # MAIN is republished between plan and apply
            other.execute(text("UPDATE snapshots SET index_generation = index_generation + 1 WHERE repo_id = :r AND kind = 'MAIN'"),
                          {"r": repo})
            other.commit()
        return plan

    monkeypatch.setattr(overlay, "build_plan", plan_then_main_moves)
    with pytest.raises(overlay.StaleBase):
        build(db, sf, repo, pr)
    assert pr_snapshot(db, repo) is None


def test_untrusted_main_is_refused(db, engine, repo, sf, indexed, tmp_path):
    pr = clone_tree(indexed, tmp_path / "pr")
    db.execute(text("UPDATE snapshots SET tree_digest = 'bogus' WHERE repo_id = :r AND kind = 'MAIN'"), {"r": repo})
    db.commit()
    with pytest.raises(overlay.BaseUntrusted):
        build(db, sf, repo, pr)
    assert pr_snapshot(db, repo) is None


def test_overlay_build_blocks_main_publication_while_it_resolves(db, engine, repo, sf, indexed, tmp_path):
    """The FOR SHARE lock on MAIN's row makes a concurrent publication wait (it takes the row FOR UPDATE first)."""
    with Session(engine) as holder:
        holder.execute(text("SELECT index_generation FROM snapshots WHERE repo_id = :r AND kind = 'MAIN' FOR SHARE"), {"r": repo})
        done = threading.Event()

        def publisher():
            with Session(engine) as other:
                other.execute(text("SELECT index_generation FROM snapshots WHERE repo_id = :r AND kind = 'MAIN' FOR UPDATE"), {"r": repo})
                other.rollback()
            done.set()

        t = threading.Thread(target=publisher)
        t.start()
        time.sleep(0.5)
        assert not done.is_set(), "MAIN publication did not wait for the overlay's share lock"
        holder.rollback()
        t.join(10)
        assert done.is_set()


# ---------------------------------------------------------------- isolation and lifecycle

def test_main_is_untouched_and_pr_rows_are_not_reachable_from_main(db, engine, repo, sf, indexed, tmp_path):
    before = main_checksum(db, repo)
    pr = clone_tree(indexed, tmp_path / "pr")
    write(pr, {"new.py": "def n():\n    return 1\n"})
    (pr / "pricing.py").unlink()
    commit_all(pr)
    build(db, sf, repo, pr)
    assert main_checksum(db, repo) == before
    main_id = main_snapshot(db, repo)
    n = db.execute(text("SELECT count(*) FROM files WHERE snapshot_id = :m AND change_type IN ('ADDED','MODIFIED','DELETED')"),
                   {"m": main_id}).scalar()
    assert n == 0
    pid = pr_snapshot(db, repo)
    assert {r[0] for r in db.execute(text("SELECT file_path FROM effective_files(:p)"), {"p": pid})} == {
        "checkout.py", "tests/test_pricing.py", "new.py"}
    assert {r[0] for r in db.execute(text("SELECT file_path FROM effective_files(:m)"), {"m": main_id})} == set(SAMPLE_TREE)


def test_delete_overlay_removes_every_pr_row_and_nothing_of_main(db, engine, repo, sf, indexed, tmp_path):
    before = main_checksum(db, repo)
    pr = clone_tree(indexed, tmp_path / "pr")
    (pr / "pricing.py").unlink()
    commit_all(pr)
    build(db, sf, repo, pr)
    pid = pr_snapshot(db, repo)
    assert overlay.delete_overlay(db, repo, 1) == 1
    for table, col in (("files", "snapshot_id"), ("pr_resolution_overrides", "pr_snapshot_id"), ("pr_edge_overrides", "pr_snapshot_id")):
        assert db.execute(text(f"SELECT count(*) FROM {table} WHERE {col} = :p"), {"p": pid}).scalar() == 0
    assert main_checksum(db, repo) == before
    assert overlay.delete_overlay(db, repo, 1) == 0                # idempotent


def test_two_pull_requests_are_independent_and_rebuild_replaces_in_place(db, engine, make_repo, repo, sf, indexed, tmp_path):
    a = clone_tree(indexed, tmp_path / "a")
    write(a, {"a_only.py": "def a():\n    return 1\n"})
    commit_all(a)
    b = clone_tree(indexed, tmp_path / "b")
    (b / "pricing.py").unlink()
    commit_all(b)
    build(db, sf, repo, a, number=1)
    build(db, sf, repo, b, number=2)
    assert_layer_equals_fresh(db, make_repo, repo, a, number=1)
    assert_layer_equals_fresh(db, make_repo, repo, b, number=2)
    first = pr_snapshot(db, repo, 1)
    build(db, sf, repo, a, number=1)
    assert pr_snapshot(db, repo, 1) != first
    assert db.execute(text("SELECT count(*) FROM snapshots WHERE repo_id = :r AND kind = 'PR'"), {"r": repo}).scalar() == 2


def test_main_rebuild_swap_drops_pr_layers_of_the_retired_base_and_queues_their_rebuild(db, engine, repo, sf, indexed, tmp_path):
    pr = clone_tree(indexed, tmp_path / "pr")
    write(pr, {"x.py": "def x():\n    return 1\n"})
    commit_all(pr)
    build(db, sf, repo, pr)
    engine_index(db, engine, repo, indexed, full=True)             # shadow rebuild + swap: the old MAIN is reclaimed
    assert db.execute(text("SELECT count(*) FROM snapshots WHERE repo_id = :r AND kind = 'PR'"), {"r": repo}).scalar() == 0
    assert db.execute(text("SELECT count(*) FROM snapshots WHERE repo_id = :r AND kind = 'RETIRED'"), {"r": repo}).scalar() == 0
    # ...and the rebuild of that layer against the new MAIN is queued (requeue runs before the old rows are reclaimed)
    assert db.execute(text("SELECT lane FROM index_jobs WHERE repo_id = :r AND kind = 'PR_OVERLAY' AND status = 'QUEUED'"),
                      {"r": repo}).scalars().all() == ["PR:1"]


# ---------------------------------------------------------------- PR impact

def test_pr_impact_is_recorded_against_the_base_graph(db, engine, repo, sf, indexed, tmp_path):
    pr = clone_tree(indexed, tmp_path / "pr")
    write(pr, {"pricing.py": "def apply_discount(price, pct, extra):\n    return price\n"})   # signature change
    commit_all(pr)
    out = build(db, sf, repo, pr)
    assert out.impact_run is not None
    run = db.execute(text("SELECT kind, pr_number, status FROM impact_runs WHERE repo_id = :r AND kind = 'PR'"), {"r": repo}).one()
    assert (run.kind, run.pr_number, run.status) == ("PR", 1, "COMPLETED")
    names = {r[0] for r in db.execute(text("SELECT file_path FROM impact_nodes WHERE run_id = :i AND state = 'IMPACTED'"),
                                       {"i": out.impact_run})}
    assert "checkout.py" in names
