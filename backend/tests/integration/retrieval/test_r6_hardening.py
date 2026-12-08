"""R6: every route is guarded, every request is read-only, and reads stay consistent while a scan runs."""
import threading
import uuid

import pytest
from fastapi.routing import APIRoute

from app.routes import retrieval as routes
from tests.integration.retrieval.helpers import commit_all, ingest_repo, url, write_files

ROUTES = [r for r in routes.router.routes if isinstance(r, APIRoute)]
SAMPLE = uuid.uuid4()


def concrete(path_template: str) -> tuple[str, dict]:
    tail = path_template.replace("/api/repositories/{repository_id}/", "")
    tail = (tail.replace("{scan_id}", str(SAMPLE)).replace("{symbol_id}", str(SAMPLE))
            .replace("{call_id}", str(SAMPLE)).replace("{import_id}", str(SAMPLE)))
    params = {"path": "pricing.py", "q": "x", "name": "x", "qualified_name": "x"}
    return tail, params


def test_the_route_table_is_what_the_matrix_assumes():
    """If a retrieval route is added, this fails until the authorization matrix below covers it."""
    got = sorted((sorted(r.methods - {"HEAD", "OPTIONS"})[0], r.path) for r in ROUTES)
    assert len(got) == 31 and all(m == "GET" for m, _ in got), got           # 26 + entity-references, its evidence, entities, entity relations, graph
    assert not any(r.methods & {"POST", "PUT", "PATCH", "DELETE"} for r in ROUTES)


@pytest.mark.parametrize("route", ROUTES, ids=lambda r: r.path.rsplit("}/", 1)[-1])
def test_every_route_requires_login_and_hides_other_users_repositories(client, real, route):
    tail, params = concrete(route.path)
    anon = client.anon.get(url(real.alpha, tail), params=params)
    assert anon.status_code in (401, 403)
    # bob does not own alpha: the answer is the same 404 as for a repository that does not exist at all
    other = client.bob.get(url(real.alpha, tail), params=params)
    missing = client.bob.get(f"/api/repositories/{2**62}/{tail}", params=params)
    assert other.status_code == missing.status_code == 404
    assert other.json() == missing.json()


@pytest.mark.parametrize("route", ROUTES, ids=lambda r: r.path.rsplit("}/", 1)[-1])
def test_every_route_uses_the_guarded_dependency(route):
    deps = {d.call for d in route.dependant.dependencies}
    assert routes.get_retrieval in deps


def test_error_bodies_do_not_leak_internals(client, real):
    bad = [("file", {"path": "../../etc/passwd"}), ("file/source", {"path": "a\\b"}),
           ("symbols/not-a-uuid", {}), ("tree", {"path": "x" * 5000}), ("symbols/search", {"q": "a" * 500})]
    for tail, params in bad:
        r = client.alice.get(url(real.alpha, tail), params=params)
        assert r.status_code in (404, 422), (tail, r.status_code)
        body = r.text
        for secret in ("Traceback", "sqlalchemy", "psycopg", "/Users/", "workspaces", "SELECT "):
            assert secret not in body, (tail, secret)


# ----------------------------------------------------------------------------------- concurrency

def test_reads_stay_consistent_while_the_repository_is_rescanned(db, real, client):
    """
    Readers hammer file, symbol and source endpoints while the repository is re-ingested with new content.
    Every response must be a success, a coherent snapshot of the old or the new commit, and never a 5xx.
    """
    alpha = real.alpha
    old = alpha.head()
    stop = threading.Event()
    failures, seen = [], set()

    def reader():
        while not stop.is_set():
            for tail, params in (("summary", {}), ("file", {"path": "pricing.py"}),
                                 ("file/source", {"path": "pricing.py"}), ("tree", {}),
                                 ("symbols/search", {"q": "apply_discount"})):
                r = client.alice.get(url(alpha, tail), params=params)
                if r.status_code >= 500:
                    failures.append((tail, r.status_code, r.text[:200]))
                elif r.status_code == 200:
                    snap = r.json().get("snapshot") or {}
                    if snap.get("commit_sha"):
                        seen.add(snap["commit_sha"])
                    if tail == "file/source":
                        d = r.json()["data"]
                        if d["commit_sha"] != snap["commit_sha"] or d["integrity"] == "MISMATCH":
                            failures.append((tail, "incoherent", d["commit_sha"], snap["commit_sha"]))
                elif r.status_code not in (409,):
                    failures.append((tail, r.status_code, r.text[:200]))

    threads = [threading.Thread(target=reader) for _ in range(4)]
    for t in threads:
        t.start()
    try:
        for i in range(3):
            write_files(alpha.source, {"pricing.py": f"def apply_discount(price, pct):\n    return price - {i}\n"})
            commit_all(alpha.source, f"change {i}")
            alpha.ingest_again()
    finally:
        stop.set()
        for t in threads:
            t.join(timeout=60)
    assert not failures, failures[:5]
    assert seen and alpha.head() != old, seen
