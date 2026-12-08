"""B2-B4: bounded single-use OAuth state, mandatory Secure cookies, explicit CORS allowlist."""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from app import security_config as sc
from app.services.oauth_state import OAuthStateStore


# ---------- B2: OAuth state store ----------

class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_state_is_single_use():
    store = OAuthStateStore()
    s = store.issue()
    assert store.consume(s) is True
    assert store.consume(s) is False


def test_unknown_state_refused():
    assert OAuthStateStore().consume("never-issued") is False


def test_state_expires():
    clock = Clock()
    store = OAuthStateStore(ttl_seconds=600, clock=clock)
    s = store.issue()
    clock.t += 599
    assert store.consume(s) is True
    s2 = store.issue()
    clock.t += 601
    assert store.consume(s2) is False


def test_memory_is_bounded_and_expired_entries_are_purged():
    clock = Clock()
    store = OAuthStateStore(ttl_seconds=60, max_entries=100, clock=clock)
    for _ in range(10_000):
        store.issue()
    assert len(store) == 100
    clock.t += 61
    assert len(store) == 0


def test_eviction_drops_oldest_first():
    store = OAuthStateStore(max_entries=3)
    states = [store.issue() for _ in range(4)]
    assert store.consume(states[0]) is False        # evicted
    assert all(store.consume(s) for s in states[1:])


def test_concurrent_consume_succeeds_exactly_once():
    store = OAuthStateStore()
    s = store.issue()
    barrier = threading.Barrier(32)

    def attempt(_):
        barrier.wait()
        return store.consume(s)

    with ThreadPoolExecutor(32) as pool:
        results = list(pool.map(attempt, range(32)))
    assert results.count(True) == 1


def test_concurrent_issue_respects_the_bound_and_gives_unique_values():
    store = OAuthStateStore(max_entries=500)
    with ThreadPoolExecutor(16) as pool:
        issued = list(pool.map(lambda _: store.issue(), range(4000)))
    assert len(set(issued)) == 4000
    assert len(store) == 500


def test_invalid_configuration_rejected():
    with pytest.raises(ValueError):
        OAuthStateStore(ttl_seconds=0)
    with pytest.raises(ValueError):
        OAuthStateStore(max_entries=0)


# ---------- B3: cookie Secure attribute ----------

LOCAL = {"FRONTEND_URL": "http://localhost:5173"}


def test_local_http_development_keeps_working():
    assert sc.cookie_secure(LOCAL) is False
    assert sc.cookie_secure({}) is False                                   # default frontend is local http
    assert sc.cookie_secure({**LOCAL, "COOKIE_SECURE": "false"}) is False
    assert sc.cookie_secure({"FRONTEND_URL": "http://127.0.0.1:5173"}) is False


def test_production_defaults_to_secure():
    assert sc.cookie_secure({"FRONTEND_URL": "https://app.example.com"}) is True
    assert sc.cookie_secure({"FRONTEND_URL": "https://app.example.com", "COOKIE_SECURE": ""}) is True


def test_production_cannot_disable_secure():
    for frontend in ("https://app.example.com", "http://app.example.com", "http://localhost.evil.com"):
        with pytest.raises(sc.ConfigError):
            sc.cookie_secure({"FRONTEND_URL": frontend, "COOKIE_SECURE": "false"})


def test_secure_can_be_forced_on_locally_and_garbage_is_rejected():
    assert sc.cookie_secure({**LOCAL, "COOKIE_SECURE": "true"}) is True
    with pytest.raises(sc.ConfigError):
        sc.cookie_secure({**LOCAL, "COOKIE_SECURE": "maybe"})


# ---------- B4: CORS allowlist ----------

def test_default_allowlist_is_the_frontend_origin():
    assert sc.allowed_origins({"FRONTEND_URL": "https://app.example.com/"}) == ["https://app.example.com"]
    assert sc.allowed_origins({}) == ["http://localhost:5173"]


def test_explicit_allowlist_is_normalised_and_deduplicated():
    env = {"ALLOWED_ORIGINS": "https://a.example.com, https://B.example.com/ ,https://a.example.com"}
    assert sc.allowed_origins(env) == ["https://a.example.com", "https://b.example.com"]


@pytest.mark.parametrize("bad", [
    "*", "https://*.example.com", "https://a.example.com,*",
    "http://app.example.com",               # plain http outside localhost
    "https://app.example.com/path", "app.example.com", "ftp://x.example.com",
])
def test_wildcards_and_malformed_origins_rejected(bad):
    with pytest.raises(sc.ConfigError):
        sc.allowed_origins({"ALLOWED_ORIGINS": bad})


def test_validate_fails_fast_on_either_problem():
    sc.validate(LOCAL)
    with pytest.raises(sc.ConfigError):
        sc.validate({"FRONTEND_URL": "https://app.example.com", "COOKIE_SECURE": "false"})
    with pytest.raises(sc.ConfigError):
        sc.validate({"ALLOWED_ORIGINS": "*"})


def test_cors_does_not_reflect_unlisted_origins():
    """The real middleware, configured from the allowlist: a foreign origin gets no CORS grant, a listed one does."""
    from fastapi import FastAPI
    from fastapi.middleware.cors import CORSMiddleware
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.add_middleware(CORSMiddleware, allow_origins=sc.allowed_origins({"ALLOWED_ORIGINS": "https://app.example.com"}),
                       allow_credentials=True, allow_methods=["*"], allow_headers=["*"])

    @app.get("/x")
    def x():
        return {}

    c = TestClient(app)
    ok = c.get("/x", headers={"Origin": "https://app.example.com"})
    assert ok.headers["access-control-allow-origin"] == "https://app.example.com"
    assert ok.headers["access-control-allow-credentials"] == "true"
    for evil in ("https://evil.example.com", "https://app.example.com.evil.com", "null"):
        r = c.get("/x", headers={"Origin": evil})
        assert "access-control-allow-origin" not in r.headers
        pre = c.options("/x", headers={"Origin": evil, "Access-Control-Request-Method": "GET"})
        assert "access-control-allow-origin" not in pre.headers


# ---------- wiring: the routes use the store and the helper ----------

def test_callback_rejects_replayed_and_foreign_state(monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    from app.routes import auth

    monkeypatch.setattr(auth, "GITHUB_CLIENT_ID", "cid")
    monkeypatch.setattr(auth, "GITHUB_CLIENT_SECRET", None)     # stops after the state check (500) when state is valid
    c = TestClient(app, follow_redirects=False)

    login = c.get("/api/auth/github/login")
    state = login.cookies.get("oauth_state") or login.headers["set-cookie"].split("oauth_state=")[1].split(";")[0]
    assert "Secure" not in login.headers["set-cookie"]          # local http dev

    def callback(query_state, cookie_state):
        """One request from a client whose only cookie is `oauth_state` (the test client's own jar must not add the login cookie)."""
        fresh = TestClient(app, follow_redirects=False)
        fresh.cookies.set("oauth_state", cookie_state)
        return fresh.get("/api/auth/github/callback", params={"code": "c", "state": query_state})

    # wrong cookie / never-issued state: 400
    assert callback(state, "other").status_code == 400
    assert callback("forged", "forged").status_code == 400
    # valid once: passes the state check (then stops on the missing secret) ...
    assert callback(state, state).status_code == 500
    # ... and replay is refused
    assert callback(state, state).status_code == 400


def test_login_cookie_is_secure_in_production(monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    from app.routes import auth

    monkeypatch.setattr(auth, "GITHUB_CLIENT_ID", "cid")
    monkeypatch.setenv("FRONTEND_URL", "https://app.example.com")
    monkeypatch.delenv("COOKIE_SECURE", raising=False)
    r = TestClient(app, follow_redirects=False).get("/api/auth/github/login")
    assert "Secure" in r.headers["set-cookie"]
    assert "HttpOnly" in r.headers["set-cookie"]
