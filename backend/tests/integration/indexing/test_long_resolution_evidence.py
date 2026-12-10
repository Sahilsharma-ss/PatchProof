"""
Long resolution evidence and resolver failures (migration 0014).

A candidate's reason is evidence: a Python source root ("root:<path>"), a JavaScript lookup route, the path of an HTML
document a DOM id was found in. Under 0013 the column was varchar(40) and one long value aborted resolution for the whole
scan (indexing PatchProof itself: every one of 40,538 references stayed PENDING). These tests index trees whose evidence
is far longer than 40 characters through the real engine (full, incremental, PR overlay) and check that it is stored
whole, and that a resolver failure is atomic, visible (scan, health, log) and retried on the next run.
"""
import dataclasses
import logging
import shutil
import textwrap
from pathlib import Path

import psycopg
import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DataError
from sqlalchemy.orm import Session

from app.indexing import engine as engine_mod
from app.indexing import overlay
from app.indexing.canonical import diff_dumps, dump_snapshot
from app.resolution import service as resolution_service
from app.resolution.javascript import modules as js_modules
from database.models import Repository, Scan, Snapshot

from .harness import assert_equivalent, commit_all, engine_index, fresh_dump, init_git, main_snapshot

FIXTURES = Path(__file__).resolve().parents[2] / "benchmarks/resolution/fixtures"
DEEP_PY = "services/platform/backend-monorepo/tests/benchmarks/resolution/fixtures/python"
PAGES = "frontend/applications/customer-portal/public/pages/account-settings"
LONG_VIA = "several_extensions_" + "x" * 300              # a lookup route far beyond any varchar(40)/(60)

SQL_ERROR = DataError(
    "INSERT INTO reference_candidates (repo_id, import_id, candidate_symbol_id, candidate_file_id, rank, reason) "
    "VALUES (%(repo_id)s::UUID, %(import_id)s::UUID, %(candidate_symbol_id)s::UUID, %(candidate_file_id)s::UUID, "
    "%(rank)s::INTEGER, %(reason)s::VARCHAR)",
    {"repo_id": "00910853-da1f-474c-a06a-dcf92fee21bd", "reason": "root:secret/internal/path"},
    psycopg.errors.StringDataRightTruncation("value too long for type character varying(40)"))


def write(root: Path, files: dict) -> None:
    for rel, code in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(code))


def deep_tree(root: Path) -> Path:
    """A src-layout Python project nested deep (ambiguous `utils` across two roots) and a DOM id found in two pages."""
    init_git(root)
    shutil.copytree(FIXTURES / "python/src_layout", root / DEEP_PY / "src_layout")
    write(root, {f"{PAGES}/profile/index.html": '<html><body><div id="app"></div></body></html>',
                 f"{PAGES}/billing/index.html": '<html><body><div id="app"></div></body></html>',
                 "frontend/shared/js/mount.js": 'const el = document.getElementById("app");\nel.textContent = "hi";\n'})
    commit_all(root)
    return root


@pytest.fixture()
def repo(db, make_repo):
    rid = make_repo()
    db.commit()
    return rid


@pytest.fixture()
def sf(engine):
    return lambda: Session(engine)


def reasons(db, repo, snapshot_id=None):
    """{reason: kind} of the stored candidates of MAIN (or a given snapshot)."""
    db.rollback()
    sid = snapshot_id or main_snapshot(db, repo)
    rows = db.execute(text("""
        SELECT rc.reason, CASE WHEN rc.import_id IS NOT NULL THEN 'import' WHEN rc.ref_id IS NOT NULL THEN e.ref_kind ELSE 'call' END
        FROM reference_candidates rc
        LEFT JOIN imports i ON i.repo_id = rc.repo_id AND i.import_id = rc.import_id
        LEFT JOIN entity_references e ON e.repo_id = rc.repo_id AND e.ref_id = rc.ref_id
        LEFT JOIN files f ON f.repo_id = rc.repo_id AND f.file_id = coalesce(i.file_id, e.file_id)
        WHERE rc.repo_id = :r AND f.snapshot_id = :s"""), {"r": repo, "s": sid}).all()
    return {r: k for r, k in rows}


def resolution_counts(db, repo):
    db.rollback()
    return resolution_service.coverage_counts(db, repo, main_snapshot(db, repo))


def latest_scan(db, repo) -> Scan:
    db.rollback()
    return db.scalars(select(Scan).where(Scan.repo_id == repo).order_by(Scan.started_at.desc()).limit(1)).one()


def health(db, repo) -> str:
    db.rollback()
    return db.scalar(select(Repository.index_health).where(Repository.repo_id == repo))


def failing_resolver(real):
    """Run the real resolver (so it really writes inside the savepoint), then fail like the 0013 overflow did."""
    def resolve(*a, **k):
        real(*a, **k)
        raise SQL_ERROR
    return resolve


# ---------------------------------------------------------------- long evidence through every indexing path

def test_full_index_stores_long_python_root_and_dom_path_evidence_whole(db, engine, repo, tmp_path):
    root = deep_tree(tmp_path / "w")
    out = engine_index(db, engine, repo, root)
    assert not out.resolution_failed
    got = reasons(db, repo)
    for kind, want in (("import", f"root:{DEEP_PY}/src_layout/lib"), ("import", f"root:{DEEP_PY}/src_layout/src"),
                       ("JS_DOM_ID", f"{PAGES}/profile/index.html"), ("JS_DOM_ID", f"{PAGES}/billing/index.html")):
        assert got.get(want) == kind and len(want) > 40, want
    assert latest_scan(db, repo).status == "COMPLETED" and health(db, repo) == "OK"
    assert "PENDING" not in resolution_counts(db, repo)["imports"]


def test_incremental_change_keeps_long_evidence_and_equals_a_fresh_index(db, engine, make_repo, repo, tmp_path):
    root = deep_tree(tmp_path / "w")
    engine_index(db, engine, repo, root)
    write(root, {f"{PAGES}/notifications/preferences/email/index.html": '<html><body><p id="app"></p></body></html>',
                 f"{DEEP_PY}/src_layout/scripts/runner.py": "import utils\nimport mylib.engine\n\nutils\n"})
    commit_all(root)
    out = engine_index(db, engine, repo, root)
    assert out.scan_id and not out.resolution_failed and not out.rebuilt
    assert f"{PAGES}/notifications/preferences/email/index.html" in reasons(db, repo)
    assert_equivalent(db, make_repo, repo, main_snapshot(db, repo), root, "after a change with long evidence")


def test_pr_overlay_with_long_evidence_equals_a_fresh_index_of_the_pr_tree(db, engine, make_repo, repo, sf, tmp_path):
    main = deep_tree(tmp_path / "main")
    engine_index(db, engine, repo, main)
    before = reasons(db, repo)
    pr = tmp_path / "pr"
    shutil.copytree(main, pr, ignore=shutil.ignore_patterns(".git"))
    init_git(pr)
    write(pr, {f"{PAGES}/security/two-factor-authentication/index.html": '<html><body><b id="app"></b></body></html>'})
    commit_all(pr)
    db.commit()
    overlay.build_overlay(repo, pr_number=7, workspace=pr, head_sha="c" * 40, session_factory=sf)
    db.rollback()
    pr_id = db.scalar(select(Snapshot.snapshot_id).where(Snapshot.repo_id == repo, Snapshot.kind == "PR", Snapshot.pr_number == 7))
    stored = db.execute(text("SELECT candidates FROM pr_resolution_overrides WHERE pr_snapshot_id = :s AND candidates IS NOT NULL"),
                        {"s": pr_id}).scalars().all()
    assert any(c.get("reason") == f"{PAGES}/security/two-factor-authentication/index.html" for cands in stored for c in cands)
    diff = diff_dumps(dump_snapshot(db, repo, pr_id, layered=True), fresh_dump(db, make_repo, pr))
    assert not diff, "\n".join(diff)
    assert reasons(db, repo) == before                       # MAIN untouched by the PR layer


def test_long_javascript_lookup_route_is_stored_whole(db, engine, make_repo, repo, tmp_path, monkeypatch):
    """Today's JavaScript routes are short; the column must not care when one is not (here 319 characters)."""
    real_find = js_modules.ModuleIndex.find

    def find(self, spec, importer):
        look = real_find(self, spec, importer)
        return dataclasses.replace(look, via=LONG_VIA) if look.kind == "AMBIGUOUS" else look
    monkeypatch.setattr(js_modules.ModuleIndex, "find", find)

    root = tmp_path / "w"
    init_git(root)
    write(root, {"web/src/features/checkout/util.js": "export const total = 1;\n",
                 "web/src/features/checkout/util.mjs": "export const total = 2;\n",
                 "web/src/features/checkout/page.js": 'import "./util";\n'})
    commit_all(root)
    out = engine_index(db, engine, repo, root)
    assert not out.resolution_failed
    assert [k for r, k in reasons(db, repo).items() if r == LONG_VIA] == ["import"]


# ---------------------------------------------------------------- failure: atomic, visible, retried

def test_resolver_failure_publishes_facts_rolls_back_every_resolution_write_and_degrades_health(
        db, engine, repo, tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(engine_mod, "resolve_incremental", failing_resolver(engine_mod.resolve_incremental))
    root = deep_tree(tmp_path / "w")
    with caplog.at_level(logging.ERROR, logger="patchproof.indexing"):
        out = engine_index(db, engine, repo, root)
    assert out.resolution_failed and out.generation == 1

    db.rollback()
    snap = db.get(Snapshot, main_snapshot(db, repo))
    assert snap.status == "READY"                               # the facts are published ...
    assert db.scalar(text("SELECT count(*) FROM files WHERE snapshot_id = :s"), {"s": snap.snapshot_id}) == 12
    counts = resolution_counts(db, repo)                         # ... but none of the resolver's writes survived
    assert all(set(v) <= {"PENDING"} for v in counts.values()), counts
    assert reasons(db, repo) == {}

    scan = latest_scan(db, repo)
    assert scan.status == "COMPLETED_WITH_ERRORS" and health(db, repo) == "DEGRADED"
    for stored in (scan.error_message, scan.resolution_stats["error"]):
        assert "StringDataRightTruncation: value too long for type character varying(40)" in stored
        for secret in ("INSERT INTO", "parameters", "00910853", "secret/internal", "%(repo_id)s"):
            assert secret not in stored, (secret, stored)
    ref = scan.resolution_stats["error"].rsplit("log ref ", 1)[1].rstrip(")")
    logged = [r for r in caplog.records if ref in r.getMessage()]
    assert logged and "INSERT INTO reference_candidates" in str(logged[0].exc_info[1])   # full detail stays in the log


def test_next_run_without_file_changes_retries_resolution_and_restores_health(db, engine, make_repo, repo, tmp_path, monkeypatch):
    real = engine_mod.resolve_incremental
    root = deep_tree(tmp_path / "w")
    monkeypatch.setattr(engine_mod, "resolve_incremental", failing_resolver(real))
    engine_index(db, engine, repo, root)
    monkeypatch.setattr(engine_mod, "resolve_incremental", real)

    out = engine_index(db, engine, repo, root)                  # same commit, no file changed
    assert out.resolution_retried and not out.resolution_failed and out.parsed == 0
    assert health(db, repo) == "OK" and latest_scan(db, repo).status == "COMPLETED"
    assert len(reasons(db, repo)) == 4
    assert_equivalent(db, make_repo, repo, main_snapshot(db, repo), root, "after the retry")

    again = engine_index(db, engine, repo, root)                # the retry is not repeated once it succeeded
    assert not again.resolution_retried


def test_retry_after_a_failed_incremental_run_also_re_resolves_unchanged_dependents(db, engine, make_repo, repo, tmp_path,
                                                                                   monkeypatch):
    """The failed run changed a module its dependents call; only a full re-resolution can bring them up to date."""
    real = engine_mod.resolve_incremental
    root = tmp_path / "w"
    init_git(root)
    write(root, {"pricing.py": "def apply_discount(price, pct):\n    return price\n",
                 "checkout.py": "from pricing import apply_discount\n\ndef checkout(p):\n    return apply_discount(p, 10)\n"})
    commit_all(root)
    engine_index(db, engine, repo, root)
    write(root, {"pricing.py": "def discount(price, pct):\n    return price\n"})        # checkout.py now calls nothing real
    commit_all(root)
    monkeypatch.setattr(engine_mod, "resolve_incremental", failing_resolver(real))
    assert engine_index(db, engine, repo, root).resolution_failed
    monkeypatch.setattr(engine_mod, "resolve_incremental", real)
    assert engine_index(db, engine, repo, root).resolution_retried
    assert_equivalent(db, make_repo, repo, main_snapshot(db, repo), root, "dependents after the retry")


def test_a_failed_overlay_resolution_leaves_no_partial_pr_layer_and_main_untouched(db, engine, repo, sf, tmp_path, monkeypatch):
    main = deep_tree(tmp_path / "main")
    engine_index(db, engine, repo, main)
    before = reasons(db, repo)
    pr = tmp_path / "pr"
    shutil.copytree(main, pr, ignore=shutil.ignore_patterns(".git"))
    init_git(pr)
    write(pr, {f"{PAGES}/x/index.html": '<html><body><i id="app"></i></body></html>'})
    commit_all(pr)
    db.commit()
    monkeypatch.setattr(overlay, "resolve_incremental", failing_resolver(overlay.resolve_incremental))
    with pytest.raises(DataError):
        overlay.build_overlay(repo, pr_number=8, workspace=pr, head_sha="d" * 40, session_factory=sf)
    db.rollback()
    pr_rows = db.execute(text("""SELECT s.status, (SELECT count(*) FROM files f WHERE f.snapshot_id = s.snapshot_id),
                                        (SELECT count(*) FROM pr_resolution_overrides o WHERE o.pr_snapshot_id = s.snapshot_id)
                                 FROM snapshots s WHERE s.repo_id = :r AND s.kind = 'PR' AND s.pr_number = 8"""), {"r": repo}).all()
    assert all(status != "READY" and files == 0 and overrides == 0 for status, files, overrides in pr_rows), pr_rows
    assert reasons(db, repo) == before
