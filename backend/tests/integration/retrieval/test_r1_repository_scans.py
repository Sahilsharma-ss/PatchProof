"""R1: repository summary, snapshot info, scan history/detail, parse problems (service level and HTTP)."""
import uuid

import pytest
from sqlalchemy import event

from app.retrieval import (InvalidArgument, NotFound, RetrievalService, SnapshotNotReady, authorize_repository,
                           read_transaction)
from database.models.snapshot import Scan, Snapshot
from tests.integration.retrieval.helpers import (add_file, add_main_snapshot, add_pr_snapshot, add_repo, ingest_repo,
                                                 link, uniq)


def service(db, user_id, ingested):
    return RetrievalService(db, authorize_repository(db, user_id, ingested.github_repo_id))


class StatementCounter:
    """Counts SQL statements issued on an engine while active."""

    def __init__(self, engine):
        self.engine, self.count = engine, 0

    def __enter__(self):
        event.listen(self.engine, "before_cursor_execute", self._hit)
        return self

    def __exit__(self, *exc):
        event.remove(self.engine, "before_cursor_execute", self._hit)

    def _hit(self, *args, **kwargs):
        self.count += 1


# --------------------------------------------------------------------- summary

def test_summary_of_a_scanned_repository(db, real):
    with read_transaction(db):
        env = service(db, real.alice, real.alpha).get_repository_summary()
    d = env.data
    assert d.repository.full_name == real.alpha.repo.full_name
    assert d.repository.github_repo_id == real.alpha.github_repo_id
    assert d.snapshot_state == "READY"
    assert env.snapshot.kind == "MAIN" and env.snapshot.commit_sha == real.alpha.head()
    c = d.counts
    assert c.files_total == 6
    assert c.files_by_language == {"python": 5, "javascript": 1}
    assert c.files_by_parse_status == {"PARSED": 3, "PARTIAL": 2, "FAILED": 1}
    assert c.symbols_total >= 10 and c.symbols_by_type["FUNCTION"] >= 7 and c.symbols_by_type["CLASS"] == 1
    assert c.symbols_total == sum(c.symbols_by_type.values())
    assert c.calls_total > 0 and set(c.calls_by_resolution) == {"PENDING"}        # nothing is resolved yet
    assert c.imports_total == 2 and set(c.imports_by_resolution) == {"PENDING"}
    assert d.last_scan.status == "COMPLETED_WITH_ERRORS" and d.last_scan.files_failed == 1


def test_counts_are_isolated_between_repositories(db, real):
    with read_transaction(db):
        a = service(db, real.alice, real.alpha).get_repository_summary().data
        b = service(db, real.bob, real.beta).get_repository_summary().data
    assert a.counts.files_total == 6 and b.counts.files_total == 1
    assert b.counts.symbols_total == 1 and set(b.counts.files_by_parse_status) == {"PARSED"}


def test_summary_before_any_snapshot(db, world):
    repo = add_repo(db, "fresh")
    link(db, world.alice, repo)
    db.commit()
    with read_transaction(db):
        env = RetrievalService(db, authorize_repository(db, world.alice, repo.github_repo_id)).get_repository_summary()
    assert env.snapshot is None and env.data.snapshot_state == "NOT_STARTED"
    assert env.data.counts is None and env.data.last_scan is None
    assert env.data.repository.full_name == repo.full_name


def test_summary_while_building_hides_the_placeholder_commit(db, world):
    repo = add_repo(db, "building")
    link(db, world.alice, repo)
    add_main_snapshot(db, repo, status="BUILDING", commit="0" * 40)
    db.commit()
    with read_transaction(db):
        env = RetrievalService(db, authorize_repository(db, world.alice, repo.github_repo_id)).get_repository_summary()
    assert env.data.snapshot_state == "BUILDING" and env.data.counts is None
    assert env.snapshot.status == "BUILDING" and env.snapshot.commit_sha is None


# -------------------------------------------------------------------- snapshot

def test_snapshot_info(db, real):
    with read_transaction(db):
        env = service(db, real.alice, real.alpha).get_snapshot_info()
    d = env.data
    assert (d.kind, d.status, d.commit_sha, d.branch_name) == ("MAIN", "READY", real.alpha.head(), "main")
    assert d.ready_at is not None and d.created_at is not None
    assert d.last_scan.scan_type == "FULL" and d.last_scan.to_commit_sha == real.alpha.head()
    assert (d.source.checked, d.source.available) == (False, None)                # never probed unless asked


def test_snapshot_info_without_a_snapshot_is_not_ready(db, world):
    repo = add_repo(db, "nosnap")
    link(db, world.alice, repo)
    db.commit()
    with read_transaction(db), pytest.raises(SnapshotNotReady) as exc:
        RetrievalService(db, authorize_repository(db, world.alice, repo.github_repo_id)).get_snapshot_info()
    assert exc.value.to_dict()["state"] == "NOT_STARTED"


# ---------------------------------------------------------------------- scans

def test_scan_history_newest_first_with_two_scans(db, real):
    real.alpha.ingest_again()                                                      # second, incremental scan
    with read_transaction(db):
        env = service(db, real.alice, real.alpha).list_scans()
    scans = env.data
    assert [s.scan_type for s in scans] == ["INCREMENTAL", "FULL"]
    assert scans[0].started_at >= scans[1].started_at
    inc = scans[0]
    assert (inc.files_added, inc.files_updated, inc.files_unchanged) == (0, 0, 5)  # the FAILED file is not "unchanged"
    assert inc.duration_seconds is not None and inc.snapshot_kind == "MAIN" and inc.pr_number is None
    assert env.page.returned == 2 and env.page.has_more is False


def test_scan_pagination_filter_and_bounds(db, real):
    real.alpha.ingest_again()
    real.alpha.ingest_again()
    with read_transaction(db):
        svc = service(db, real.alice, real.alpha)
        first = svc.list_scans(limit=2)
        second = svc.list_scans(limit=2, offset=2)
        everything = svc.list_scans(limit=200).data
        clamped = svc.list_scans(limit=10_000)
        filtered = svc.list_scans(status="COMPLETED_WITH_ERRORS")
    assert first.page.has_more is True and second.page.has_more is False and second.page.returned == 1
    assert [s.scan_id for s in first.data + second.data] == [s.scan_id for s in everything]
    assert clamped.page.limit == 200
    assert filtered.page.returned == 3 and all(s.status == "COMPLETED_WITH_ERRORS" for s in filtered.data)
    with read_transaction(db):
        svc = service(db, real.alice, real.alpha)
        assert svc.list_scans(status="FAILED").data == []
        for bad in (dict(limit=0), dict(limit=-1), dict(offset=-1), dict(offset=10_001), dict(status="WRONG"),
                    dict(limit="5")):
            with pytest.raises(InvalidArgument):
                svc.list_scans(**bad)


def test_scan_detail_includes_current_parse_problems(db, real):
    with read_transaction(db):
        svc = service(db, real.alice, real.alpha)
        scan_id = svc.list_scans().data[0].scan_id
        d = svc.get_scan(scan_id).data
    assert d.scan.scan_id == scan_id and d.problems_scope == "CURRENT_SNAPSHOT"
    assert d.current_problem_counts == {"PARTIAL": 2, "FAILED": 1}
    paths = {p.file_path: p for p in d.current_problem_files}
    assert set(paths) == {"legacy.py", "view.jsx", "bad.py"}
    assert paths["legacy.py"].parse_status == "PARTIAL" and paths["legacy.py"].quality.complete is False
    assert "recovered" in paths["legacy.py"].quality.message
    assert paths["bad.py"].parse_status == "FAILED"
    assert d.current_problem_files_truncated is False


def test_scan_of_another_repository_is_not_found(db, real):
    with read_transaction(db):
        beta_scan = service(db, real.bob, real.beta).list_scans().data[0].scan_id
        with pytest.raises(NotFound):
            service(db, real.alice, real.alpha).get_scan(beta_scan)               # exists, but not hers
        with pytest.raises(NotFound):
            service(db, real.alice, real.alpha).get_scan(str(uuid.uuid4()))       # unknown
        for bad in ("nope", "", "123", None):
            with pytest.raises(InvalidArgument):
                service(db, real.alice, real.alpha).get_scan(bad)


def test_failed_first_clone_is_visible_in_scan_history(db, real, tmp_path):
    broken = ingest_repo(db, tmp_path, real.alice, {"a.py": "x = 1\n"}, "broken", clone_url=str(tmp_path / "missing"))
    with read_transaction(db):
        svc = service(db, real.alice, broken)
        summary = svc.get_repository_summary()
        scans = svc.list_scans().data
        with pytest.raises(SnapshotNotReady):
            svc.list_parse_problems()
    assert summary.data.snapshot_state == "FAILED" and summary.data.counts is None
    assert summary.snapshot.commit_sha is None                                     # placeholder commit hidden
    assert len(scans) == 1 and scans[0].status == "FAILED" and "clone/update failed" in scans[0].error_message
    assert scans[0].to_commit_sha is None


# ----------------------------------------------------------------- parse problems

def test_parse_problems_listing_and_filters(db, real):
    with read_transaction(db):
        svc = service(db, real.alice, real.alpha)
        everything = svc.list_parse_problems()
        partial = svc.list_parse_problems(status="PARTIAL")
        failed = svc.list_parse_problems(status="FAILED")
    assert [p.file_path for p in everything.data] == ["bad.py", "legacy.py", "view.jsx"]   # FAILED first, then by path
    assert sorted(p.file_path for p in partial.data) == ["legacy.py", "view.jsx"]
    assert [p.file_path for p in failed.data] == ["bad.py"]
    for p in everything.data:
        assert p.quality.complete is False and p.quality.status == p.parse_status and p.quality.message
    with read_transaction(db):
        with pytest.raises(InvalidArgument):
            service(db, real.alice, real.alpha).list_parse_problems(status="PARSED")


def test_parse_problems_pagination(db, real):
    with read_transaction(db):
        svc = service(db, real.alice, real.alpha)
        p1 = svc.list_parse_problems(limit=2)
        p2 = svc.list_parse_problems(limit=2, offset=2)
    assert p1.page.has_more and not p2.page.has_more
    assert [p.file_path for p in p1.data + p2.data] == ["bad.py", "legacy.py", "view.jsx"]


def test_clean_repository_has_no_parse_problems(db, real):
    with read_transaction(db):
        env = service(db, real.bob, real.beta).list_parse_problems()
    assert env.data == [] and env.page.returned == 0 and env.page.has_more is False


# --------------------------------------------------- PR snapshots must not leak into MAIN views

def test_pr_snapshot_rows_do_not_leak_into_main_views(db, real):
    from sqlalchemy import select as sa_select
    main = db.scalar(sa_select(Snapshot).where(Snapshot.repo_id == real.alpha.repo_id, Snapshot.kind == "MAIN"))
    pr = add_pr_snapshot(db, real.alpha.repo, main, number=9)
    add_file(db, pr, "pr_only_failed.py", parse_status="FAILED", parse_error="boom")
    add_file(db, pr, "pr_only_partial.py", parse_status="PARTIAL", parse_error="half")
    add_file(db, pr, "pricing.py")                                                  # the PR's version of a MAIN file
    db.add(Scan(repo_id=real.alpha.repo_id, snapshot_id=pr.snapshot_id, scan_type="PR_OVERLAY",
                status="COMPLETED", to_commit_sha=pr.head_sha, files_added=3))
    db.commit()

    with read_transaction(db):
        svc = service(db, real.alice, real.alpha)
        summary = svc.get_repository_summary().data
        problems = svc.list_parse_problems().data
        scans = svc.list_scans().data
        main_scan = svc.get_scan(next(s.scan_id for s in scans if s.snapshot_kind == "MAIN")).data
    assert summary.counts.files_total == 6 and summary.counts.files_by_parse_status == {"PARSED": 3, "PARTIAL": 2, "FAILED": 1}
    assert {p.file_path for p in problems} == {"legacy.py", "view.jsx", "bad.py"}
    assert main_scan.current_problem_counts == {"PARTIAL": 2, "FAILED": 1}
    assert summary.last_scan.snapshot_kind == "MAIN"                                # latest scan of MAIN, not the PR's
    pr_scans = [s for s in scans if s.snapshot_kind == "PR"]
    assert len(pr_scans) == 1 and pr_scans[0].pr_number == 9 and pr_scans[0].scan_type == "PR_OVERLAY"


# --------------------------------------------------------------- performance guard

def test_summary_and_scans_use_a_constant_number_of_queries(db, engine, real, tmp_path):
    big_tree = {f"pkg/m{i}.py": f"def f{i}():\n    return g{i}()\n" for i in range(40)}
    big = ingest_repo(db, tmp_path, real.alice, big_tree, "big")

    def measure(ingested):
        with read_transaction(db):
            svc = service(db, real.alice, ingested)
            with StatementCounter(engine) as c1:
                svc.get_repository_summary()
            with StatementCounter(engine) as c2:
                svc.list_scans()
            with StatementCounter(engine) as c3:
                svc.list_parse_problems()
        return c1.count, c2.count, c3.count

    small, large = measure(real.alpha), measure(big)
    print(f"query counts (summary, scans, problems): small repo {small}, large repo {large}")
    assert small == large                                                           # does not grow with data
    assert small[0] <= 8 and small[1] <= 2 and small[2] <= 2                        # budget


# ---------------------------------------------------------------------------- HTTP

@pytest.fixture()
def client(real):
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

    return type("C", (), {"alice": login(real.alice), "bob": login(real.bob), "anon": TestClient(app)})


def url(ingested, tail):
    return f"/api/repositories/{ingested.github_repo_id}/{tail}"


def test_http_requires_login(client, real):
    for tail in ("summary", "snapshot", "scans", f"scans/{uuid.uuid4()}", "parse-problems"):
        assert client.anon.get(url(real.alpha, tail)).status_code == 401, tail


def test_http_hides_other_users_repositories(client, real):
    for tail in ("summary", "snapshot", "scans", "parse-problems"):
        r = client.bob.get(url(real.alpha, tail))
        assert r.status_code == 404 and r.json() == {"detail": "Repository not found.", "code": "NOT_FOUND"}, tail
    unknown = client.alice.get("/api/repositories/987654321098/summary")
    assert unknown.status_code == 404 and unknown.json()["code"] == "NOT_FOUND"


def test_http_invalid_repository_ids(client, real):
    assert client.alice.get("/api/repositories/abc/summary").status_code == 422
    r = client.alice.get(f"/api/repositories/{2 ** 70}/summary")
    assert r.status_code == 422 and r.json()["code"] == "INVALID_ARGUMENT"


def test_http_summary_contract(client, real):
    r = client.alice.get(url(real.alpha, "summary"))
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"snapshot", "data", "page"} and body["page"] is None
    assert body["snapshot"]["commit_sha"] == real.alpha.head()
    assert body["data"]["counts"]["calls_by_resolution"] == {"PENDING": body["data"]["counts"]["calls_total"]}
    assert body["data"]["repository"]["github_repo_id"] == real.alpha.github_repo_id


def test_http_scans_pagination_and_errors(client, real):
    real.alpha.ingest_again()
    r = client.alice.get(url(real.alpha, "scans?limit=1"))
    assert r.status_code == 200 and r.json()["page"] == {"limit": 1, "offset": 0, "returned": 1, "has_more": True, "total": None}
    assert client.alice.get(url(real.alpha, "scans?limit=0")).json()["code"] == "INVALID_ARGUMENT"
    assert client.alice.get(url(real.alpha, "scans?offset=99999")).status_code == 422
    assert client.alice.get(url(real.alpha, "scans?status=NOPE")).status_code == 422
    sid = r.json()["data"][0]["scan_id"]
    detail = client.alice.get(url(real.alpha, f"scans/{sid}"))
    assert detail.status_code == 200 and detail.json()["data"]["scan"]["scan_id"] == sid
    assert client.bob.get(url(real.alpha, f"scans/{sid}")).status_code == 404
    assert client.alice.get(url(real.alpha, "scans/not-a-uuid")).status_code == 422


def test_http_parse_problems_and_not_ready(client, real, db, tmp_path):
    ok = client.alice.get(url(real.alpha, "parse-problems?status=PARTIAL"))
    assert ok.status_code == 200 and {p["file_path"] for p in ok.json()["data"]} == {"legacy.py", "view.jsx"}
    broken = ingest_repo(db, tmp_path, real.alice, {"a.py": "x = 1\n"}, "broken2", clone_url=str(tmp_path / "missing"))
    r = client.alice.get(url(broken, "parse-problems"))
    assert r.status_code == 409 and r.json() == {"detail": "The repository snapshot is not ready (FAILED).",
                                                 "code": "SNAPSHOT_NOT_READY", "state": "FAILED"}
    assert client.alice.get(url(broken, "summary")).status_code == 200              # summary still works


def test_http_endpoints_do_not_write(client, real):
    """GET retrieval requests leave no trace in the database beyond the session touch."""
    from database.connection import SessionLocal
    from sqlalchemy import func, select
    from database.models.snapshot import Scan
    with SessionLocal() as s:
        before = s.scalar(select(func.count()).select_from(Scan))
    for tail in ("summary", "snapshot", "scans", "parse-problems"):
        client.alice.get(url(real.alpha, tail))
    with SessionLocal() as s:
        assert s.scalar(select(func.count()).select_from(Scan)) == before


def test_every_http_request_runs_in_a_read_only_repeatable_read_transaction(client, real, monkeypatch):
    import app.routes.retrieval as routes
    seen = []
    original = routes.begin_read_transaction

    def spy(db, *a, **k):
        original(db, *a, **k)
        from sqlalchemy import text
        seen.append((db.scalar(text("SHOW transaction_isolation")), db.scalar(text("SHOW transaction_read_only"))))

    monkeypatch.setattr(routes, "begin_read_transaction", spy)
    for tail in ("summary", "snapshot", "scans", "parse-problems"):
        assert client.alice.get(url(real.alpha, tail)).status_code == 200
    assert seen == [("repeatable read", "on")] * 4
