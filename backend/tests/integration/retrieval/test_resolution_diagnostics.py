"""A failed reference resolution is visible through the API (health, scan flag) with a message safe to display."""
import psycopg
from sqlalchemy import select, update
from sqlalchemy.exc import DataError

from app.services import parse_stage
from database.connection import SessionLocal
from database.models.snapshot import Scan, Snapshot
from tests.integration.retrieval.helpers import git

SQL_ERROR = DataError("INSERT INTO reference_candidates (reason) VALUES (%(reason)s::VARCHAR)",
                      {"reason": "root:private/internal/path", "repo_id": "00910853-da1f-474c-a06a-dcf92fee21bd"},
                      psycopg.errors.StringDataRightTruncation("value too long for type character varying(40)"))


def url(ingested, tail: str) -> str:
    return f"/api/repositories/{ingested.github_repo_id}/{tail}"


def rescan(ingested):
    """The legacy scan path (ingest -> run_parse_stage) on the already cloned workspace."""
    with SessionLocal() as s:
        sid = s.scalar(select(Snapshot.snapshot_id).where(Snapshot.repo_id == ingested.repo_id, Snapshot.kind == "MAIN"))
        parse_stage.run_parse_stage(s, repo_id=ingested.repo_id, snapshot_id=sid, workspace_path=ingested.workspace,
                                    commit_sha=git(ingested.workspace, "rev-parse", "HEAD"))


def summary(client, ingested):
    r = client.alice.get(url(ingested, "summary"))
    assert r.status_code == 200
    return r.json()["data"]


def test_failed_resolution_degrades_health_flags_the_scan_and_is_retried(client, real, monkeypatch):
    s = summary(client, real.alpha)
    assert s["repository"]["index_health"] == "OK" and s["last_scan"]["resolution_failed"] is False
    good = s["counts"]["calls_by_resolution"]

    real_resolve = parse_stage.resolve_incremental

    def failing(*a, **k):
        real_resolve(*a, **k)
        raise SQL_ERROR
    monkeypatch.setattr(parse_stage, "resolve_incremental", failing)
    rescan(real.alpha)

    s = summary(client, real.alpha)
    assert s["repository"]["index_health"] == "DEGRADED"
    last = s["last_scan"]
    assert last["resolution_failed"] is True and last["status"] == "COMPLETED_WITH_ERRORS"
    assert "StringDataRightTruncation: value too long for type character varying(40) (log ref " in last["error_message"]
    for secret in ("INSERT INTO", "private/internal", "00910853", "parameters"):
        assert secret not in last["error_message"]
    assert s["counts"]["calls_by_resolution"] == good        # the failed pass is rolled back whole; the last good state stays

    detail = client.alice.get(url(real.alpha, f"scans/{last['scan_id']}")).json()["data"]["scan"]
    assert detail["resolution_failed"] is True and detail["error_message"] == last["error_message"]

    monkeypatch.setattr(parse_stage, "resolve_incremental", real_resolve)
    rescan(real.alpha)                                          # nothing changed: the retry re-resolves everything
    s = summary(client, real.alpha)
    assert s["repository"]["index_health"] == "OK" and s["last_scan"]["resolution_failed"] is False
    assert s["counts"]["calls_by_resolution"] == {"EXACT": 2, "EXTERNAL": 1, "UNRESOLVED": 2}


def test_a_message_stored_before_sanitising_is_scrubbed_when_read(client, real):
    raw = ("reference resolution failed (references stay unresolved until the next scan): DataError: "
           "(psycopg.errors.StringDataRightTruncation) value too long for type character varying(40) "
           "[SQL: INSERT INTO reference_candidates (repo_id) VALUES (%(repo_id)s::UUID)] "
           "[parameters: [{'repo_id': UUID('00910853-da1f-474c-a06a-dcf92fee21bd'), 'candi | 1 file(s) failed. x.py: SyntaxError")
    with SessionLocal() as s:
        scan_id = s.scalar(select(Scan.scan_id).where(Scan.repo_id == real.alpha.repo_id).order_by(Scan.started_at.desc()).limit(1))
        s.execute(update(Scan).where(Scan.scan_id == scan_id).values(error_message=raw, resolution_stats={"error": "DataError"}))
        s.commit()
    for body in (client.alice.get(url(real.alpha, "scans")).json()["data"][0],
                 client.alice.get(url(real.alpha, f"scans/{scan_id}")).json()["data"]["scan"]):
        assert "INSERT INTO" not in body["error_message"] and "00910853" not in body["error_message"]
        assert body["error_message"].endswith("[SQL details omitted] | 1 file(s) failed. x.py: SyntaxError")
        assert body["resolution_failed"] is True
