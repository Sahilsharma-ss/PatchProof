"""
S7: authorization freshness (docs/23 section 10). Every transition with and without the webhook, a dropped webhook caught within the
bound, a GitHub outage honouring AUTH_MAX_STALE, a revoked link giving the unknown-repository 404. A fake clock and a fake verifier
drive everything; GitHub is never called.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.authz import freshness, hook
from app.authz.freshness import InstallationView, LinkCheck, Verdict
from app.authz.github_verifier import GitHubVerifier
from app.indexing import queue, webhooks, worker
from app.retrieval import NotFound, authorize_repository
from tests.integration.retrieval.helpers import add_repo, add_user, delete_users, link

T0 = datetime(2030, 1, 1, 12, 0, tzinfo=timezone.utc)
TTL = timedelta(minutes=15)
MAX = timedelta(hours=24)


class FakeVerifier:
    """Answers from tables the test edits; counts calls. `outage` makes every call inconclusive."""

    def __init__(self):
        self.links: dict[tuple, LinkCheck] = {}
        self.installations: dict[int, InstallationView] = {}
        self.default = LinkCheck(Verdict.ALLOWED)
        self.outage = False
        self.calls = 0

    def check_link(self, *, installation_id, github_repo_id, github_user_id):
        self.calls += 1
        if self.outage:
            return LinkCheck(Verdict.INCONCLUSIVE, "outage")
        return self.links.get((installation_id, github_repo_id), self.default)

    def installation_view(self, installation_id):
        self.calls += 1
        if self.outage:
            return InstallationView("UNKNOWN")
        return self.installations.get(installation_id, InstallationView("ACTIVE", repos={}))


@pytest.fixture(autouse=True)
def _policy(monkeypatch):
    monkeypatch.setenv("AUTH_TTL_SECONDS", str(int(TTL.total_seconds())))
    monkeypatch.setenv("AUTH_MAX_STALE_SECONDS", str(int(MAX.total_seconds())))


class W:
    pass


@pytest.fixture()
def w(db, engine):
    w = W()
    w.alice, w.bob = add_user(db, "alice"), add_user(db, "bob")
    w.inst = 4242000 + int(uuid.uuid4().int % 100000)
    w.repo = add_repo(db, "one")
    w.repo2 = add_repo(db, "two")
    for r in (w.repo, w.repo2):
        r.installation_id = w.inst
    link(db, w.alice, w.repo, "OWNER")
    link(db, w.alice, w.repo2, "OWNER")
    db.execute(text("UPDATE user_repositories SET verified_at = :t"), {"t": T0})        # (only this test's rows exist for these users)
    db.commit()
    w.v = FakeVerifier()
    w.db = db
    yield w
    db.rollback()
    s = Session(engine)
    s.execute(text("DELETE FROM access_events WHERE installation_id = :i OR repo_id IN (:a, :b)"), {"i": w.inst, "a": w.repo.repo_id, "b": w.repo2.repo_id})
    s.execute(text("DELETE FROM github_installations WHERE installation_id = :i"), {"i": w.inst})
    s.commit()
    delete_users(s, [w.alice, w.bob])
    s.close()


def can_read(w, repo=None, user=None, now=T0):
    w.db.rollback()
    try:
        authorize_repository(w.db, user or w.alice, (repo or w.repo).github_repo_id, now=now)
        return True
    except NotFound:
        return False


def state(w, repo=None):
    w.db.rollback()
    return w.db.execute(text("SELECT revoked_at IS NOT NULL AS revoked, source FROM user_repositories WHERE user_id=:u AND repo_id=:r"),
                        {"u": w.alice, "r": (repo or w.repo).repo_id}).one()


def events(w, name):
    w.db.rollback()
    return w.db.scalar(text("SELECT count(*) FROM access_events WHERE event = :e AND (installation_id = :i OR repo_id IN (:a, :b))"),
                       {"e": name, "i": w.inst, "a": w.repo.repo_id, "b": w.repo2.repo_id})


# ---------------------------------------------------------------------------------------------------- policy

def test_policy_values_are_validated(monkeypatch):
    monkeypatch.setenv("AUTH_TTL_SECONDS", "900")
    monkeypatch.setenv("AUTH_MAX_STALE_SECONDS", "600")
    with pytest.raises(RuntimeError):
        freshness.max_stale()
    monkeypatch.setenv("AUTH_TTL_SECONDS", "abc")
    with pytest.raises(RuntimeError):
        freshness.ttl()


# ---------------------------------------------------------------------------------------------------- 1. read time

def test_a_fresh_link_is_used_without_calling_github(w):
    now = T0 + TTL - timedelta(seconds=1)
    assert freshness.ensure_fresh(w.db, w.alice, w.repo.github_repo_id, w.v, now=now) == "FRESH"
    assert w.v.calls == 0 and can_read(w, now=now)


def test_a_stale_link_is_reverified_and_renewed(w):
    now = T0 + TTL + timedelta(seconds=1)
    w.v.links[(w.inst, w.repo.github_repo_id)] = LinkCheck(Verdict.ALLOWED, private=False)
    assert freshness.ensure_fresh(w.db, w.alice, w.repo.github_repo_id, w.v, now=now) == "RENEWED"
    assert w.v.calls == 1
    w.db.rollback()
    assert w.db.scalar(text("SELECT verified_at FROM user_repositories WHERE user_id=:u AND repo_id=:r"), {"u": w.alice, "r": w.repo.repo_id}) == now
    assert w.db.scalar(text("SELECT visibility FROM repositories WHERE repo_id=:r"), {"r": w.repo.repo_id}) == "public"
    assert freshness.ensure_fresh(w.db, w.alice, w.repo.github_repo_id, w.v, now=now + timedelta(minutes=1)) == "FRESH"     # not asked again
    assert w.v.calls == 1


def test_definitive_denial_revokes_and_gives_the_unknown_repository_answer(w):
    now = T0 + TTL + timedelta(seconds=1)
    w.v.links[(w.inst, w.repo.github_repo_id)] = LinkCheck(Verdict.DENIED, "repository no longer in the installation")
    assert freshness.ensure_fresh(w.db, w.alice, w.repo.github_repo_id, w.v, now=now) == "REVOKED"
    assert state(w).revoked and not can_read(w, now=now)
    assert can_read(w, repo=w.repo2, now=now)                                    # other repositories are not affected
    assert events(w, "REVOKED") == 1
    with pytest.raises(NotFound) as unknown:
        authorize_repository(w.db, w.alice, 987654321098, now=now)
    with pytest.raises(NotFound) as revoked:
        authorize_repository(w.db, w.alice, w.repo.github_repo_id, now=now)
    assert str(unknown.value) == str(revoked.value) and unknown.value.to_dict() == revoked.value.to_dict()


def test_outage_keeps_access_until_the_hard_cap_then_denies(w):
    w.v.outage = True
    inside = T0 + TTL + timedelta(hours=1)
    assert freshness.ensure_fresh(w.db, w.alice, w.repo.github_repo_id, w.v, now=inside) == "KEPT_STALE"
    assert can_read(w, now=inside) and events(w, "CHECK_INCONCLUSIVE") == 1
    just_before = T0 + MAX - timedelta(seconds=1)
    assert freshness.ensure_fresh(w.db, w.alice, w.repo.github_repo_id, w.v, now=just_before) == "KEPT_STALE"
    assert can_read(w, now=just_before)
    after = T0 + MAX + timedelta(seconds=1)
    freshness.ensure_fresh(w.db, w.alice, w.repo.github_repo_id, w.v, now=after)
    assert not can_read(w, now=after)                                           # AUTH_MAX_STALE: never honoured
    w.v.outage = False                                                          # GitHub is back: the owner's next verified grant restores it
    freshness.grant(w.db, w.alice, w.repo.repo_id, source="CLONE", now=after)
    w.db.commit()
    assert can_read(w, now=after)


def test_max_stale_holds_even_if_a_caller_forgets_ensure_fresh(w):
    assert can_read(w, now=T0 + MAX - timedelta(minutes=1))
    assert not can_read(w, now=T0 + MAX + timedelta(minutes=1))


def test_a_verifier_that_raises_is_inconclusive_never_allowed(w):
    class Boom:
        def check_link(self, **k):
            raise RuntimeError("boom")
    now = T0 + TTL + timedelta(seconds=1)
    assert freshness.ensure_fresh(w.db, w.alice, w.repo.github_repo_id, Boom(), now=now) == "KEPT_STALE"


def test_someone_without_a_link_gets_nothing_to_renew(w):
    assert freshness.ensure_fresh(w.db, w.bob, w.repo.github_repo_id, w.v, now=T0 + TTL * 2) == "NO_LINK"
    assert w.v.calls == 0 and not can_read(w, user=w.bob)


# ---------------------------------------------------------------------------------------------------- 3. webhooks, with and without delivery

def deliver(w, event, payload):
    payload = {**payload, "installation": {"id": w.inst}}
    out = webhooks.handle_delivery(w.db, delivery_id=f"s7-{uuid.uuid4()}", event=event, body=json.dumps(payload).encode(), payload=payload)
    w.db.execute(text("DELETE FROM webhook_deliveries WHERE delivery_id LIKE 's7-%'"))
    w.db.commit()
    return out


def test_installation_deleted_with_the_webhook_revokes_at_once_and_pauses_indexing(w):
    queue.enqueue(w.db, w.repo.repo_id, "INCREMENTAL")
    w.db.commit()
    out = deliver(w, "installation", {"action": "deleted"})
    assert out["status"] == "access_revoked"
    assert not can_read(w) and not can_read(w, repo=w.repo2)
    w.db.rollback()
    assert w.db.scalar(text("SELECT access_state FROM repositories WHERE repo_id=:r"), {"r": w.repo.repo_id}) == "REVOKED"
    assert w.db.scalar(text("SELECT count(*) FROM index_jobs WHERE repo_id=:r AND status='QUEUED'"), {"r": w.repo.repo_id}) == 0
    assert w.db.scalar(text("SELECT state FROM github_installations WHERE installation_id=:i"), {"i": w.inst}) == "DELETED"


def test_installation_deleted_without_the_webhook_is_caught_by_the_reconciler(w):
    w.v.installations[w.inst] = InstallationView("DELETED")
    out = freshness.reconcile_installation(w.db, w.inst, w.v, now=T0 + timedelta(minutes=5))
    assert out["revoked"] == 2 and out["paused"] == 2
    assert not can_read(w) and not can_read(w, repo=w.repo2)


def test_installation_deleted_without_webhook_or_reconciler_is_caught_at_the_next_read_after_the_ttl(w):
    w.v.links[(w.inst, w.repo.github_repo_id)] = LinkCheck(Verdict.DENIED, "installation removed")
    now = T0 + TTL + timedelta(minutes=1)                         # a dropped webhook: exposure is bounded by AUTH_TTL
    assert can_read(w, now=T0 + TTL - timedelta(seconds=1))
    assert freshness.ensure_fresh(w.db, w.alice, w.repo.github_repo_id, w.v, now=now) == "REVOKED"
    assert not can_read(w, now=now)


def test_suspend_revokes_and_unsuspend_restores_the_repository_but_not_the_link(w):
    deliver(w, "installation", {"action": "suspend"})
    assert not can_read(w)
    deliver(w, "installation", {"action": "unsuspend"})
    w.db.rollback()
    assert w.db.scalar(text("SELECT access_state FROM repositories WHERE repo_id=:r"), {"r": w.repo.repo_id}) == "ACTIVE"
    assert not can_read(w)                                         # a user is linked again only by a verified grant (clone / sign-in)
    freshness.grant(w.db, w.alice, w.repo.repo_id, source="LOGIN", now=T0)
    w.db.commit()
    assert can_read(w)


def test_repository_removed_from_the_installation_webhook(w):
    out = deliver(w, "installation_repositories", {"action": "removed", "repositories_removed": [{"id": w.repo.github_repo_id}]})
    assert out["status"] == "access_revoked"
    assert not can_read(w) and can_read(w, repo=w.repo2)
    assert deliver(w, "installation_repositories", {"action": "added", "repositories_added": [{"id": 1}]})["status"] == "access_noop"


def test_repository_deleted_privatized_and_transferred(w):
    assert deliver(w, "repository", {"action": "deleted", "repository": {"id": w.repo.github_repo_id}})["status"] == "access_revoked"
    assert not can_read(w)
    # privatized: not revoked by the webhook, but the next read must re-verify (even inside the TTL)
    assert deliver(w, "repository", {"action": "privatized", "repository": {"id": w.repo2.github_repo_id}})["status"] == "access_marked"
    w.v.links[(w.inst, w.repo2.github_repo_id)] = LinkCheck(Verdict.DENIED, "no longer visible")
    assert freshness.ensure_fresh(w.db, w.alice, w.repo2.github_repo_id, w.v, now=T0 + timedelta(seconds=30)) == "REVOKED"


def test_a_marked_link_still_honours_max_stale_during_an_outage(w):
    real = freshness.utcnow()                                      # the webhook path stamps with the real clock, so this test uses it too
    w.db.execute(text("UPDATE user_repositories SET verified_at = :t"), {"t": real})
    w.db.commit()
    deliver(w, "repository", {"action": "transferred", "repository": {"id": w.repo.github_repo_id}})
    w.v.outage = True
    later = real + timedelta(minutes=1)
    assert freshness.ensure_fresh(w.db, w.alice, w.repo.github_repo_id, w.v, now=later) == "KEPT_STALE"     # marked: re-verified at once
    assert can_read(w, now=later)                                                                             # outage: kept within MAX_STALE
    assert not can_read(w, now=real + MAX + timedelta(minutes=17))


def test_webhook_for_an_unknown_repository_or_malformed_payload_changes_nothing(w):
    assert deliver(w, "repository", {"action": "deleted", "repository": {"id": 987654321098}})["status"] == "access_noop"
    assert deliver(w, "repository", {"action": "deleted"})["status"] == "ignored_malformed"
    assert can_read(w)


# ---------------------------------------------------------------------------------------------------- 4. reconciliation

def test_reconciler_revokes_repositories_that_left_the_installation_and_refreshes_the_rest(w):
    w.v.installations[w.inst] = InstallationView("ACTIVE", 1, "alice", "User", repos={
        w.repo2.github_repo_id: {"private": True, "full_name": "alice/two-renamed", "default_branch": "trunk"}})
    out = freshness.reconcile_installation(w.db, w.inst, w.v, now=T0)
    assert out["revoked"] == 1 and out["paused"] == 1 and out["updated"] == 1
    assert not can_read(w) and can_read(w, repo=w.repo2)
    w.db.rollback()
    row = w.db.execute(text("SELECT visibility, default_branch, full_name FROM repositories WHERE repo_id=:r"), {"r": w.repo2.repo_id}).one()
    assert tuple(row) == ("private", "trunk", "alice/two-renamed")


def test_an_inconclusive_reconciliation_changes_nothing(w):
    w.v.outage = True
    out = freshness.reconcile_installation(w.db, w.inst, w.v, now=T0)
    assert out["state"] == "UNKNOWN" and can_read(w) and can_read(w, repo=w.repo2) and events(w, "RECONCILE_INCONCLUSIVE") == 1


def test_scheduling_uses_the_durable_queue_once_per_installation_per_interval(w):
    assert freshness.schedule_reconciliation(w.db, now=T0) >= 1
    w.db.rollback()
    row = w.db.execute(text("SELECT kind, lane, payload FROM index_jobs WHERE kind='RECONCILE_INSTALLATION' AND lane=:l"), {"l": f"INSTALL:{w.inst}"}).all()
    assert len(row) == 1 and row[0].payload == {"installation_id": w.inst}
    assert freshness.schedule_reconciliation(w.db, now=T0) == 0                      # already queued / recent: not duplicated


def test_worker_runs_the_reconcile_job_and_cancels_work_of_a_revoked_repository(w):
    hook.set_verifier(w.v)
    try:
        w.v.installations[w.inst] = InstallationView("DELETED")
        freshness.schedule_reconciliation(w.db, now=T0)
        # drain every runnable job of this installation's repositories (other tests' leftovers are not ours to run)
        results = []
        for _ in range(5):
            r = worker.run_once("s7-worker")
            if r is None:
                break
            results.append(r)
        assert "SUCCEEDED" in results
        assert not can_read(w) and not can_read(w, repo=w.repo2)
        queue.enqueue(w.db, w.repo.repo_id, "INCREMENTAL")
        w.db.commit()
        got = []
        for _ in range(5):
            r = worker.run_once("s7-worker")
            if r is None:
                break
            got.append(r)
        assert "CANCELLED" in got or not got                                        # paused: the job is cancelled (or superseded earlier)
    finally:
        hook.set_verifier(None)


# ---------------------------------------------------------------------------------------------------- 2. login

def test_login_rederives_links_from_github(w):
    w.v.links[(w.inst, w.repo.github_repo_id)] = LinkCheck(Verdict.DENIED, "gone")
    out = freshness.reconcile_user(w.db, w.alice, w.v, now=T0 + timedelta(minutes=1))
    assert out == {"renewed": 1, "revoked": 1, "inconclusive": 0}
    assert not can_read(w, now=T0 + timedelta(minutes=1)) and can_read(w, repo=w.repo2, now=T0 + timedelta(minutes=1))
    assert state(w, w.repo2).source == "LOGIN"
    w.v.outage = True
    assert freshness.reconcile_user(w.db, w.alice, w.v, now=T0 + timedelta(minutes=2))["inconclusive"] == 1


# ---------------------------------------------------------------------------------------------------- OWNER role (docs/33 §6b)

def role(w, repo=None):
    w.db.rollback()
    return w.db.scalar(text("SELECT role FROM user_repositories WHERE user_id=:u AND repo_id=:r"), {"u": w.alice, "r": (repo or w.repo).repo_id})


def set_role(w, value, repo=None):
    w.db.execute(text("UPDATE user_repositories SET role=:v WHERE user_id=:u AND repo_id=:r"), {"v": value, "u": w.alice, "r": (repo or w.repo).repo_id})
    w.db.commit()


STALE = T0 + TTL + timedelta(seconds=1)


def test_role_for_needs_githubs_owner_record():
    assert freshness.role_for(True) == "OWNER"
    assert freshness.role_for(False) == "MEMBER"
    assert freshness.role_for(None) is None


def test_a_refresh_upgrades_a_member_only_when_github_shows_the_user_owns_the_repository(w):
    set_role(w, "MEMBER")
    set_role(w, "MEMBER", w.repo2)
    w.v.links[(w.inst, w.repo.github_repo_id)] = LinkCheck(Verdict.ALLOWED, private=False, owner=True)
    w.v.links[(w.inst, w.repo2.github_repo_id)] = LinkCheck(Verdict.ALLOWED, private=False)        # ownership not seen
    assert freshness.ensure_fresh(w.db, w.alice, w.repo.github_repo_id, w.v, now=STALE) == "RENEWED"
    assert freshness.ensure_fresh(w.db, w.alice, w.repo2.github_repo_id, w.v, now=STALE) == "RENEWED"
    assert role(w) == "OWNER"
    assert role(w, w.repo2) == "MEMBER"                       # never promoted without GitHub's owner record
    assert events(w, "ROLE_CHANGED") == 1


def test_a_refresh_downgrades_an_owner_github_shows_is_not_the_owner(w):
    w.v.links[(w.inst, w.repo.github_repo_id)] = LinkCheck(Verdict.ALLOWED, owner=False)
    assert freshness.ensure_fresh(w.db, w.alice, w.repo.github_repo_id, w.v, now=STALE) == "RENEWED"
    assert role(w) == "MEMBER" and events(w, "ROLE_CHANGED") == 1


def test_ownership_unseen_keeps_the_stored_role(w):
    w.v.default = LinkCheck(Verdict.ALLOWED)                  # owner=None
    assert freshness.ensure_fresh(w.db, w.alice, w.repo.github_repo_id, w.v, now=STALE) == "RENEWED"
    assert role(w) == "OWNER" and events(w, "ROLE_CHANGED") == 0


def test_no_upgrade_without_a_conclusive_allowed_check(w):
    set_role(w, "MEMBER")
    assert freshness.ensure_fresh(w.db, w.alice, w.repo.github_repo_id, w.v, now=T0 + timedelta(seconds=1)) == "FRESH"
    assert role(w) == "MEMBER" and w.v.calls == 0             # a fresh link is not re-verified, so not re-roled
    w.v.outage = True
    assert freshness.ensure_fresh(w.db, w.alice, w.repo.github_repo_id, w.v, now=STALE) == "KEPT_STALE"
    assert role(w) == "MEMBER"
    w.v.outage = False
    w.v.links[(w.inst, w.repo.github_repo_id)] = LinkCheck(Verdict.DENIED, "gone", owner=True)
    assert freshness.ensure_fresh(w.db, w.alice, w.repo.github_repo_id, w.v, now=STALE) == "REVOKED"
    assert role(w) == "MEMBER" and not can_read(w, now=STALE)


def test_login_applies_the_verified_role(w):
    set_role(w, "MEMBER")
    w.v.links[(w.inst, w.repo.github_repo_id)] = LinkCheck(Verdict.ALLOWED, owner=True)
    assert freshness.reconcile_user(w.db, w.alice, w.v, now=T0 + timedelta(minutes=1))["renewed"] == 2
    assert role(w) == "OWNER" and role(w, w.repo2) == "OWNER"  # repo2: ownership unseen, stored role kept


def test_grant_creates_members_and_applies_only_a_verified_role(w):
    w.db.execute(text("DELETE FROM user_repositories WHERE user_id=:u AND repo_id=:r"), {"u": w.alice, "r": w.repo.repo_id})
    freshness.grant(w.db, w.alice, w.repo.repo_id, source="CLONE", now=T0)
    w.db.commit()
    assert role(w) == "MEMBER"
    freshness.grant(w.db, w.alice, w.repo.repo_id, role="OWNER", source="CLONE", now=T0)
    w.db.commit()
    assert role(w) == "OWNER"
    freshness.grant(w.db, w.alice, w.repo.repo_id, source="CLONE", now=T0)    # unverified re-clone keeps it
    w.db.commit()
    assert role(w) == "OWNER"


def test_clone_registration_takes_the_role_from_githubs_owner_id(w, monkeypatch):
    import app.routes.repositories as routes
    from database.connection import SessionLocal
    gh_id = w.db.scalar(text("SELECT github_id FROM users WHERE user_id=:u"), {"u": w.alice})
    w.db.execute(text("DELETE FROM user_repositories WHERE user_id=:u AND repo_id=:r"), {"u": w.alice, "r": w.repo.repo_id})
    w.db.commit()
    payload = {"id": w.repo.github_repo_id, "name": w.repo.repo_name, "full_name": w.repo.full_name, "private": False,
               "default_branch": "main", "html_url": w.repo.clone_url, "installation_id": w.inst}
    routes._register(w.alice, gh_id, {**payload, "owner_id": gh_id + 1})       # someone else's repository
    assert role(w) == "MEMBER"
    routes._register(w.alice, gh_id, {**payload, "owner_id": None})            # owner not reported: keeps the role
    assert role(w) == "MEMBER"
    routes._register(w.alice, gh_id, {**payload, "owner_id": gh_id})
    assert role(w) == "OWNER"


def test_the_verifier_reads_ownership_from_githubs_owner_id():
    assert check(_gh(USER_INSTALL, [{"id": 5, "owner": {"id": 7}}])).owner is True
    assert check(_gh(USER_INSTALL, [{"id": 5, "owner": {"id": 9}}])).owner is False
    assert check(_gh(USER_INSTALL, [{"id": 5}])).owner is None
    assert check(_gh(USER_INSTALL, [{"id": 5, "owner": {"id": True}}])).owner is None
    assert check(_gh(USER_INSTALL, [{"id": 5, "owner": {"login": "alice"}}])).owner is None    # names are not evidence


# ---------------------------------------------------------------------------------------------------- through HTTP

def test_http_a_revoked_link_is_the_unknown_repository_404_and_renewal_keeps_serving(w):
    from fastapi.testclient import TestClient
    from app.main import app
    from app.services import session_store
    from database.connection import SessionLocal
    from database.models.user import User
    with SessionLocal() as s:
        token = session_store.create_session(s, s.get(User, w.alice))
        s.commit()
    c = TestClient(app)
    c.cookies.set("patchproof_session", token)
    base = f"/api/repositories/{w.repo.github_repo_id}"
    old = freshness.utcnow() - TTL - timedelta(minutes=1)
    w.db.execute(text("UPDATE user_repositories SET verified_at = :t WHERE user_id=:u"), {"t": old, "u": w.alice})
    w.db.commit()
    hook.set_verifier(w.v)
    try:
        assert c.get(f"{base}/summary").status_code == 200                           # stale -> verified ALLOWED -> served, and renewed
        assert w.v.calls == 1 and c.get(f"{base}/summary").status_code == 200 and w.v.calls == 1
        w.db.execute(text("UPDATE user_repositories SET verified_at = :t WHERE user_id=:u"), {"t": old, "u": w.alice})
        w.db.commit()
        hook.set_verifier(w.v)                                                      # clears the in-process back-off
        w.v.links[(w.inst, w.repo.github_repo_id)] = LinkCheck(Verdict.DENIED, "removed")
        denied = c.get(f"{base}/summary")
        missing = c.get("/api/repositories/987654321098/summary")
        assert denied.status_code == 404 and denied.json() == missing.json()
        assert c.get(f"/api/repositories/{w.repo.github_repo_id}/pulls").status_code == 404
        assert c.get(f"{base}/status").status_code == 404
    finally:
        hook.set_verifier(None)


# ---------------------------------------------------------------------------------------------------- the GitHub verifier (mock transport)

def _mock(handler):
    return GitHubVerifier(client=httpx.Client(transport=httpx.MockTransport(handler)), jwt_factory=lambda: "jwt")


def _gh(installation=None, repos=None, install_status=200, token_status=201, list_status=200, boom=None):
    def handler(req: httpx.Request):
        if boom:
            raise boom
        path = req.url.path
        if path.startswith("/app/installations/") and path.endswith("/access_tokens"):
            return httpx.Response(token_status, json={"token": "t"})
        if path.startswith("/app/installations/"):
            return httpx.Response(install_status, json=installation or {})
        if path == "/installation/repositories":
            page = int(req.url.params["page"])
            batch = (repos or [])[(page - 1) * 100: page * 100]
            return httpx.Response(list_status, json={"repositories": batch})
        return httpx.Response(404)
    return handler


USER_INSTALL = {"account": {"id": 7, "login": "alice", "type": "User"}, "suspended_at": None}


def check(handler, gid=5, uid=7):
    return _mock(handler).check_link(installation_id=1, github_repo_id=gid, github_user_id=uid)


def test_verifier_verdicts():
    ok = check(_gh(USER_INSTALL, [{"id": 5, "private": True}]))
    assert ok.verdict is Verdict.ALLOWED and ok.private is True
    assert check(_gh(install_status=404)).verdict is Verdict.DENIED
    assert check(_gh({**USER_INSTALL, "suspended_at": "2030-01-01T00:00:00Z"}, [])).verdict is Verdict.DENIED
    assert check(_gh({"account": {"id": 8, "type": "User"}}, [{"id": 5}])).verdict is Verdict.DENIED                    # someone else's installation
    assert check(_gh({"account": {"id": 7, "type": "Organization"}}, [{"id": 5}])).verdict is Verdict.DENIED
    assert check(_gh(USER_INSTALL, [{"id": 6}])).verdict is Verdict.DENIED                                              # repository gone
    assert check(_gh(install_status=500)).verdict is Verdict.INCONCLUSIVE
    assert check(_gh(USER_INSTALL, token_status=403)).verdict is Verdict.INCONCLUSIVE
    assert check(_gh(USER_INSTALL, [{"id": 5}], list_status=502)).verdict is Verdict.INCONCLUSIVE
    assert check(_gh(boom=httpx.ConnectTimeout("t"))).verdict is Verdict.INCONCLUSIVE
    assert GitHubVerifier(jwt_factory=lambda: (_ for _ in ()).throw(RuntimeError("no key"))).check_link(
        installation_id=1, github_repo_id=5, github_user_id=7).verdict is Verdict.INCONCLUSIVE
    assert _mock(_gh()).check_link(installation_id=None, github_repo_id=5, github_user_id=7).verdict is Verdict.INCONCLUSIVE


def test_verifier_paginates_the_installation_listing():
    repos = [{"id": i, "private": False} for i in range(1, 251)]
    assert check(_gh(USER_INSTALL, repos), gid=250).verdict is Verdict.ALLOWED                                          # on page 3
    assert check(_gh(USER_INSTALL, repos), gid=999).verdict is Verdict.DENIED                                           # absent after every page
    view = _mock(_gh(USER_INSTALL, repos)).installation_view(1)
    assert view.state == "ACTIVE" and len(view.repos) == 250
    assert _mock(_gh(install_status=404)).installation_view(1).state == "DELETED"
    assert _mock(_gh(install_status=500)).installation_view(1).state == "UNKNOWN"
