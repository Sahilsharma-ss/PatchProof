"""
Pull request retrieval API (/api/repositories/{id}/pulls/...): effective view, overrides, pins, staleness, isolation, authorization.

The layer is built by the real engine and overlay builder from git trees; requests go through the real app with real sessions.
"""
from __future__ import annotations

import shutil
import textwrap
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.indexing import overlay
from app.services import git_workspace
from tests.integration.conftest import SAMPLE_TREE
from tests.integration.indexing.harness import engine_index, init_git
from tests.integration.indexing.harness import commit_all as h_commit_all
from tests.integration.retrieval.helpers import add_repo, add_user, delete_users, git, link

PR_FILES = {
    "pricing.py": """
        def apply_discount(price, pct, rounding=True):
            return price * (1 - pct / 100)

        class Cart:
            def total(self, items):
                return sum(items)
    """,
    "shipping.py": """
        from pricing import apply_discount

        def ship(price):
            return apply_discount(price, 5)
    """,
}
PR_DELETED = ["tests/test_pricing.py"]


def _write(root, files):
    for rel, code in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(code))


class PrWorld:
    pass


@pytest.fixture()
def prw(db, engine, workspace_root, tmp_path):
    w = PrWorld()
    made = []
    w.alice, w.bob = add_user(db, "alice"), add_user(db, "bob")
    made += [w.alice, w.bob]
    w.repo = add_repo(db, "citymatch")
    other = add_repo(db, "other")
    link(db, w.alice, w.repo, "OWNER")
    link(db, w.bob, other)
    db.commit()
    w.repo_id, w.gid = w.repo.repo_id, w.repo.github_repo_id
    w.sf = lambda: Session(engine)

    # MAIN lives in the clone itself (source retrieval reads the clone)
    w.clone = git_workspace.repo_path(w.repo.full_name)
    init_git(w.clone)
    _write(w.clone, SAMPLE_TREE)
    h_commit_all(w.clone)
    engine_index(db, engine, w.repo_id, w.clone)
    w.main_sha = git(w.clone, "rev-parse", "HEAD")

    def make_pr(number, files=PR_FILES, deleted=PR_DELETED, name=None):
        pr = tmp_path / (name or f"pr{number}")
        shutil.copytree(w.clone, pr, ignore=shutil.ignore_patterns(".git"))
        for d in deleted:
            (pr / d).unlink()
        _write(pr, files)
        init_git(pr)
        sha = h_commit_all(pr)
        git(w.clone, "fetch", "-q", str(pr), f"HEAD:refs/patchproof/pr/{number}")      # the clone keeps the head objects, as the worker does
        db.commit()
        overlay.build_overlay(w.repo_id, pr_number=number, workspace=pr, head_sha=sha, session_factory=w.sf)
        return sha

    w.make_pr = make_pr
    w.head1 = make_pr(1)

    from fastapi.testclient import TestClient
    from app.main import app
    from app.services import session_store
    from database.connection import SessionLocal
    from database.models.user import User

    def login(user_id):
        with SessionLocal() as s:
            token = session_store.create_session(s, s.get(User, user_id))
            s.commit()
        c = TestClient(app)
        c.cookies.set("patchproof_session", token)
        return c

    w.c_alice, w.c_bob, w.c_anon = login(w.alice), login(w.bob), TestClient(app)
    w.db = db
    yield w
    db.rollback()
    cleanup = Session(engine)
    delete_users(cleanup, made)
    cleanup.close()


def P(w, tail="", n=1):
    return f"/api/repositories/{w.gid}/pulls" + (f"/{n}" if n is not None else "") + (f"/{tail}" if tail else "")


def set_main_generation(w, delta):
    w.db.rollback()
    w.db.execute(text("UPDATE snapshots SET index_generation = index_generation + :d WHERE repo_id = :r AND kind = 'MAIN'"), {"d": delta, "r": w.repo_id})
    w.db.commit()


# ---------------------------------------------------------------------------------------------------- metadata and status

def test_status_and_summary(prw):
    st = prw.c_alice.get(P(prw, "status")).json()
    assert st["state"] == "CURRENT" and st["servable"] is True and st["head_sha"] == prw.head1
    assert st["base_commit_sha"] == prw.main_sha and st["base_generation"] == st["main_generation"]
    body = prw.c_alice.get(P(prw)).json()
    assert body["snapshot"] == {"kind": "PR", "status": "READY", "pr_number": 1, "head_sha": prw.head1, "base_commit_sha": prw.main_sha,
                                "base_generation": st["base_generation"], "built_at": body["snapshot"]["built_at"]}
    d = body["data"]
    assert (d["files"]["added"], d["files"]["modified"], d["files"]["deleted"]) == (1, 1, 1)
    assert d["files"]["effective_files"] == 3                       # pricing, shipping, checkout (the test file is deleted)
    assert d["overrides"]["resolutions"] >= 1
    assert d["impact"] is not None and d["impact"]["status"] == "COMPLETED"


def test_list_shows_layers_with_state(prw):
    rows = prw.c_alice.get(P(prw, n=None)).json()["data"]
    assert [(r["pr_number"], r["state"], r["servable"]) for r in rows] == [(1, "CURRENT", True)]


# ---------------------------------------------------------------------------------------------------- what changed

def test_changed_files(prw):
    rows = {r["path"]: r for r in prw.c_alice.get(P(prw, "changes/files")).json()["data"]}
    assert {p: r["change"] for p, r in rows.items()} == {"pricing.py": "MODIFIED", "shipping.py": "ADDED", "tests/test_pricing.py": "DELETED"}
    assert rows["pricing.py"]["blob_sha"] and rows["pricing.py"]["base_blob_sha"] and rows["pricing.py"]["blob_sha"] != rows["pricing.py"]["base_blob_sha"]
    assert rows["shipping.py"]["base_blob_sha"] is None and rows["tests/test_pricing.py"]["blob_sha"] is None


def test_changed_symbols_use_the_impact_classifier_and_carry_both_ids(prw):
    rows = prw.c_alice.get(P(prw, "changes/symbols")).json()["data"]
    by = {(r["path"], r["qualified_name"], r["change"]): r for r in rows if r["qualified_name"]}
    changed = by[("pricing.py", "apply_discount", "CONTRACT_CHANGED")]
    assert changed["symbol_id"] and changed["base_symbol_id"] and changed["symbol_id"] != changed["base_symbol_id"]
    assert ("shipping.py", "ship", "ADDED") in by and by[("shipping.py", "ship", "ADDED")]["base_symbol_id"] is None
    assert ("tests/test_pricing.py", "test_discount", "REMOVED") in by
    assert any(r["change"] == "FILE_DELETED" and r["path"] == "tests/test_pricing.py" for r in rows)
    # the id given for the layer is a real symbol of the layer
    assert prw.c_alice.get(P(prw, f"symbols/{changed['symbol_id']}")).status_code == 200
    # and the base id is not (MAIN's declaration was replaced by the pull request's)
    assert prw.c_alice.get(P(prw, f"symbols/{changed['base_symbol_id']}")).status_code == 404


# ---------------------------------------------------------------------------------------------------- the effective view

def test_effective_files_tree_and_outline(prw):
    paths = {f["path"] for f in prw.c_alice.get(P(prw, "files")).json()["data"]}
    assert paths == {"pricing.py", "shipping.py", "checkout.py"}
    main = {f["path"] for f in prw.c_alice.get(f"/api/repositories/{prw.gid}/files").json()["data"]}
    assert main == {"pricing.py", "checkout.py", "tests/test_pricing.py"}                   # MAIN never changed
    assert prw.c_alice.get(P(prw, "file", ) , params={"path": "tests/test_pricing.py"}).status_code == 404
    outline = prw.c_alice.get(P(prw, "file/symbols"), params={"path": "checkout.py"})       # a MAIN-owned file read through the layer
    assert outline.status_code == 200 and any(s["qualified_name"] == "checkout" for s in outline.json()["data"]["symbols"])
    found = prw.c_alice.get(P(prw, "symbols/search"), params={"q": "ship"}).json()["data"]
    assert any(s["qualified_name"] == "ship" for s in found)
    assert not prw.c_alice.get(P(prw, "symbols/search"), params={"q": "test_discount"}).json()["data"]


def test_source_is_read_at_the_pull_request_head(prw):
    body = prw.c_alice.get(P(prw, "file/source"), params={"path": "pricing.py"}).json()
    assert "rounding=True" in body["data"]["text"] and body["snapshot"]["head_sha"] == prw.head1
    base = prw.c_alice.get(f"/api/repositories/{prw.gid}/file/source", params={"path": "pricing.py"}).json()
    assert "rounding" not in base["data"]["text"]                                                  # MAIN still shows the old text
    sym = prw.c_alice.get(P(prw, "symbols/search"), params={"q": "ship"}).json()["data"][0]["symbol_id"]
    assert "apply_discount(price, 5)" in prw.c_alice.get(P(prw, f"symbols/{sym}/source")).json()["data"]["text"]


# ---------------------------------------------------------------------------------------------------- effective relationships

def test_effective_relationships_apply_overrides(prw):
    new_id = next(r["symbol_id"] for r in prw.c_alice.get(P(prw, "changes/symbols")).json()["data"]
                  if r["qualified_name"] == "apply_discount")
    rel = prw.c_alice.get(P(prw, f"symbols/{new_id}/relationships")).json()["data"]
    callers = {(c["caller"]["qualified_name"], c["overridden"]) for c in rel["callers"]}
    assert ("checkout", True) in callers                 # a MAIN call that now reaches the pull request's declaration: an override
    assert ("ship", False) in callers                    # a call owned by the pull request
    ov = prw.c_alice.get(P(prw, "overrides")).json()["data"]
    assert any(o["name"] == "apply_discount" and o["file_path"] == "checkout.py" and o["target"]["symbol_id"] == new_id for o in ov)
    # MAIN's own caller list is untouched
    base_id = next(r["base_symbol_id"] for r in prw.c_alice.get(P(prw, "changes/symbols")).json()["data"] if r["qualified_name"] == "apply_discount")
    main = prw.c_alice.get(f"/api/repositories/{prw.gid}/symbols/{base_id}/callers").json()["data"]["callers"]
    assert [c["caller"]["qualified_name"] for c in main] == ["checkout", "test_discount"]


def test_impact_of_the_pull_request(prw):
    body = prw.c_alice.get(P(prw, "impact")).json()
    run, nodes = body["data"]["run"], body["data"]["nodes"]
    assert run["status"] == "COMPLETED" and nodes
    assert any(n["qualified_name"] == "apply_discount" and n["is_seed"] for n in nodes)
    assert any(n["file_path"] == "checkout.py" for n in nodes)             # the unchanged caller is reached
    assert prw.c_alice.get(P(prw, "impact"), params={"state": "bogus"}).status_code == 422


# ---------------------------------------------------------------------------------------------------- pins and staleness

def test_pins(prw):
    ok = prw.c_alice.get(P(prw), params={"head_sha": prw.head1})
    assert ok.status_code == 200
    bad = prw.c_alice.get(P(prw), params={"head_sha": "c" * 40})
    assert bad.status_code == 409 and bad.json()["code"] == "PIN_MISMATCH" and bad.json()["layer_head_sha"] == prw.head1
    gen = ok.json()["snapshot"]["base_generation"]
    assert prw.c_alice.get(P(prw), params={"base_generation": gen}).status_code == 200
    assert prw.c_alice.get(P(prw), params={"base_generation": gen + 1}).json()["code"] == "PIN_MISMATCH"
    assert prw.c_alice.get(P(prw), params={"head_sha": "zz"}).status_code == 422


def test_a_layer_built_against_an_older_main_is_refused_everywhere_but_status(prw):
    set_main_generation(prw, 1)
    for tail in ("", "changes/files", "changes/symbols", "overrides", "impact", "files", "tree", "file/source?path=pricing.py"):
        r = prw.c_alice.get(P(prw, tail))
        assert r.status_code == 409 and r.json()["code"] == "STALE_OVERLAY", (tail, r.status_code, r.text[:200])
    st = prw.c_alice.get(P(prw, "status")).json()
    assert st["state"] == "STALE" and st["servable"] is False
    assert prw.c_alice.get(P(prw, n=None)).json()["data"][0]["state"] == "STALE"
    set_main_generation(prw, -1)
    assert prw.c_alice.get(P(prw)).status_code == 200                     # served again once consistent


def test_a_layer_that_is_not_ready_is_refused(prw):
    prw.db.rollback()
    prw.db.execute(text("UPDATE snapshots SET status = 'BUILDING' WHERE repo_id = :r AND kind = 'PR'"), {"r": prw.repo_id})
    prw.db.commit()
    r = prw.c_alice.get(P(prw))
    assert r.status_code == 409 and r.json()["code"] == "SNAPSHOT_NOT_READY"
    assert prw.c_alice.get(P(prw, "status")).json()["state"] == "BUILDING"


def test_closed_or_unknown_pull_requests_are_404(prw):
    assert prw.c_alice.get(P(prw, n=99)).status_code == 404
    assert prw.c_alice.get(P(prw, "status", n=99)).status_code == 404
    overlay.delete_overlay(prw.db, prw.repo_id, 1)
    assert prw.c_alice.get(P(prw)).status_code == 404
    assert prw.c_alice.get(P(prw, "status")).status_code == 404


# ---------------------------------------------------------------------------------------------------- isolation and authorization

def test_two_pull_requests_do_not_see_each_other(prw):
    prw.make_pr(2, files={"only_in_two.py": "def two():\n    return 2\n"}, deleted=[])
    one = {f["path"] for f in prw.c_alice.get(P(prw, "files", 1)).json()["data"]}
    two = {f["path"] for f in prw.c_alice.get(P(prw, "files", 2)).json()["data"]}
    assert "only_in_two.py" in two and "only_in_two.py" not in one
    assert "shipping.py" in one and "shipping.py" not in two and "tests/test_pricing.py" in two
    assert {r["path"] for r in prw.c_alice.get(P(prw, "changes/files", 2)).json()["data"]} == {"only_in_two.py"}
    assert prw.c_alice.get(P(prw, "file", 1), params={"path": "only_in_two.py"}).status_code == 404
    assert {r["pr_number"] for r in prw.c_alice.get(P(prw, n=None)).json()["data"]} == {1, 2}


def test_symbol_ids_of_another_layer_or_repository_do_not_resolve(prw):
    prw.make_pr(2, files={"only_in_two.py": "def two():\n    return 2\n"}, deleted=[])
    two_id = prw.c_alice.get(P(prw, "symbols/search", 2), params={"q": "two"}).json()["data"][0]["symbol_id"]
    for tail in (f"symbols/{two_id}", f"symbols/{two_id}/source", f"symbols/{two_id}/relationships"):
        assert prw.c_alice.get(P(prw, tail, 1)).status_code == 404, tail
    assert prw.c_alice.get(P(prw, f"symbols/{uuid.uuid4()}/relationships")).status_code == 404


def test_authorization(prw):
    unknown = f"/api/repositories/987654321098/pulls"
    for tail in ("", "/1", "/1/status", "/1/changes/files", "/1/changes/symbols", "/1/impact", "/1/files", "/1/file/source?path=pricing.py"):
        denied = prw.c_bob.get(f"/api/repositories/{prw.gid}/pulls{tail}")
        missing = prw.c_bob.get(unknown + tail)
        assert denied.status_code == 404 and denied.json() == missing.json(), tail
        assert prw.c_anon.get(f"/api/repositories/{prw.gid}/pulls{tail}").status_code == 401, tail


def test_the_pull_request_never_writes_main(prw):
    before = prw.db.execute(text("SELECT count(*) FROM files f JOIN snapshots s USING (snapshot_id) WHERE s.repo_id=:r AND s.kind='MAIN'"), {"r": prw.repo_id}).scalar()
    for tail in ("", "changes/files", "changes/symbols", "overrides", "impact", "files"):
        prw.c_alice.get(P(prw, tail))
    prw.db.rollback()
    after = prw.db.execute(text("SELECT count(*) FROM files f JOIN snapshots s USING (snapshot_id) WHERE s.repo_id=:r AND s.kind='MAIN'"), {"r": prw.repo_id}).scalar()
    assert before == after == 3
