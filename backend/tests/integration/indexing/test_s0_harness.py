"""S0: the canonical dump and the differential harness, exercised against TODAY's scan path."""
import os

import pytest

from app.indexing.canonical import dump_snapshot, diff_dumps
from tests.integration.conftest import SAMPLE_TREE

from .edits import Project
from .harness import assert_equivalent, fresh_dump, legacy_scan, new_repo_and_main

SEEDS = int(os.getenv("DIFF_SEEDS", "6"))
STEPS = int(os.getenv("DIFF_STEPS", "6"))


def test_two_full_indexes_of_the_same_tree_have_identical_dumps(db, make_repo, write_tree):
    root = write_tree(SAMPLE_TREE)
    assert not diff_dumps(fresh_dump(db, make_repo, root), fresh_dump(db, make_repo, root))


def test_dump_covers_every_fact_table_and_is_not_trivially_empty(db, make_repo, write_tree):
    d = fresh_dump(db, make_repo, write_tree(SAMPLE_TREE))
    for table in ("files", "symbols", "parameters", "imports", "function_calls"):
        assert d[table], table
    assert any('"resolution":"EXACT"' in row for row in d["function_calls"])
    assert any("evidence" in row and "consulted" in row for row in d["function_calls"])


def test_dump_detects_a_difference_in_resolution_evidence_location_and_metadata(db, make_repo, write_tree):
    base = fresh_dump(db, make_repo, write_tree(SAMPLE_TREE))
    moved = dict(SAMPLE_TREE)
    moved["pricing.py"] = "\n\n" + SAMPLE_TREE["pricing.py"]                    # same code, shifted lines
    assert diff_dumps(base, fresh_dump(db, make_repo, write_tree(moved))), "line shift not detected"
    unresolved = dict(SAMPLE_TREE)
    del unresolved["pricing.py"]                                                 # a resolved call becomes unresolved
    assert diff_dumps(base, fresh_dump(db, make_repo, write_tree(unresolved)))


def test_unchanged_rescan_equals_fresh(db, make_repo, write_tree):
    root = write_tree(SAMPLE_TREE)
    repo, snap = new_repo_and_main(db, make_repo)
    legacy_scan(db, repo, snap, root)
    legacy_scan(db, repo, snap, root)
    assert_equivalent(db, make_repo, repo, snap, root)


@pytest.mark.parametrize("seed", range(SEEDS))
def test_todays_scan_matches_fresh_index_after_random_edits(db, make_repo, tmp_path, seed):
    proj = Project(seed)
    root = tmp_path / "w"
    root.mkdir()
    repo, snap = new_repo_and_main(db, make_repo)
    proj.write(root)
    legacy_scan(db, repo, snap, root)
    ops = []
    for i in range(STEPS):
        ops.append(proj.step())
        proj.write(root)
        legacy_scan(db, repo, snap, root)
        assert_equivalent(db, make_repo, repo, snap, root, f"(seed {seed}, step {i + 1}, ops {ops})")
