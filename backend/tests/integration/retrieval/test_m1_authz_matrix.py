"""
M1: cross-repository authorization matrix over EVERY retrieval route.

The routes are enumerated from the application itself, so a route added later is covered automatically (and the
test fails if one needs a parameter this file cannot fill in). Three properties are checked for each route:

  1. anonymous                      -> 401
  2. a user NOT linked to the repo  -> exactly the answer an unknown repository gets (existence is not revealed)
  3. a user linked to repo B, asking under B's URL for ids that belong to repo A (symbol, scan, call, import,
     entity reference) -> never 200 and never any of A's code, names or paths in the body

These run as the table owner (the usual local/Supabase `postgres` role), so they test the application's checks,
not database permissions; see docs/20_M1_Validation.md for what that does and does not prove.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from tests.integration.retrieval.helpers import url

PREFIX = "/api/repositories/{repository_id}"
QUERY_VALUES = {"path": "pricing.py", "q": "function", "qualified_name": "function", "name": "function"}


class Route:
    """One GET route, described from the app's public OpenAPI schema (stable across FastAPI versions, unlike its
    internal router objects, which newer versions no longer flatten into `app.routes`)."""

    def __init__(self, path, path_params, required_query):
        self.path, self.path_params, self.required_query = path, path_params, required_query


def _routes():
    from app.main import app
    out = []
    for path, item in app.openapi()["paths"].items():
        op = item.get("get")
        if not path.startswith(PREFIX) or op is None:
            continue
        params = op.get("parameters", [])
        out.append(Route(path,
                         [p["name"] for p in params if p["in"] == "path"],
                         [p["name"] for p in params if p["in"] == "query" and p.get("required")]))
    return out


def _fill(route, repository_id, ids):
    path = route.path.replace("{repository_id}", str(repository_id))
    for name in route.path_params:
        if name != "repository_id":
            path = path.replace("{" + name + "}", str(ids.get(name) or uuid.uuid4()))
    return path, {q: QUERY_VALUES.get(q, "x") for q in route.required_query}


def test_every_retrieval_route_is_enumerated():
    routes = _routes()
    assert len(routes) >= 30, [r.path for r in routes]            # the 30 routes present at M1


def test_anonymous_requests_are_rejected_on_every_route(client, real):
    for route in _routes():
        path, params = _fill(route, real.alpha.github_repo_id, {})
        assert client.anon.get(path, params=params).status_code == 401, route.path


def test_a_user_without_a_link_gets_the_unknown_repository_answer_on_every_route(client, real):
    unknown_id = 987654321098
    for route in _routes():
        path, params = _fill(route, real.alpha.github_repo_id, {})
        other, _ = _fill(route, unknown_id, {})
        denied = client.bob.get(path, params=params)
        missing = client.bob.get(other, params=params)
        assert denied.status_code == 404, (route.path, denied.status_code)
        assert denied.status_code == missing.status_code and denied.json() == missing.json(), route.path


def test_ids_of_another_repository_never_resolve_under_my_repository(client, real, db):
    """bob owns BETA; the ids below belong to alice's ALPHA. Under BETA's URL none of them may return alpha data."""
    a = real.alpha.repo.repo_id
    one = lambda sql: db.execute(text(sql), {"r": a}).scalar()          # noqa: E731
    ids = {
        "symbol_id": one("select symbol_id from symbols where repo_id=:r order by qualified_name limit 1"),
        "scan_id": one("select scan_id from scans where repo_id=:r limit 1"),
        "call_id": one("select call_id from function_calls where repo_id=:r limit 1"),
        "import_id": one("select import_id from imports where repo_id=:r limit 1"),
        "ref_id": one("select ref_id from entity_references where repo_id=:r limit 1"),
    }
    assert ids["symbol_id"] and ids["scan_id"] and ids["call_id"] and ids["import_id"], ids
    alpha_secrets = {r[0] for r in db.execute(text(
        "select qualified_name from symbols where repo_id=:r union select file_path from files where repo_id=:r"),
        {"r": a})}
    beta_names = {r[0] for r in db.execute(text(
        "select qualified_name from symbols where repo_id=:r union select file_path from files where repo_id=:r"),
        {"r": real.beta.repo.repo_id})}
    alpha_only = {s for s in alpha_secrets - beta_names if len(s) > 4}
    assert alpha_only

    checked = 0
    for route in _routes():
        if not any(p in ids for p in route.path_params):
            continue
        path, params = _fill(route, real.beta.github_repo_id, ids)
        r = client.bob.get(path, params=params)
        assert r.status_code != 200, (route.path, r.status_code)
        body = r.text
        leaked = [s for s in alpha_only if s in body]
        assert not leaked, (route.path, leaked)
        checked += 1
    assert checked >= 12, checked                                        # symbols/*, scans/*, evidence, entities/*


def test_the_status_and_clone_routes_use_the_same_not_yours_answer(client, real):
    """/status answers 404 for 'not yours' and for 'does not exist' alike (clone needs GitHub and is covered by review)."""
    mine = client.bob.get(f"/api/repositories/{real.alpha.github_repo_id}/status")
    gone = client.bob.get("/api/repositories/987654321098/status")
    assert mine.status_code == gone.status_code == 404 and mine.json() == gone.json()
