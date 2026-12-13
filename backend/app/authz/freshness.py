"""
Authorization freshness policy (docs/23, section 10).

A link `(user, repository)` is FRESH when it was verified against GitHub within AUTH_TTL, and is never honoured once its last
verification is older than AUTH_MAX_STALE. Four mechanisms keep links honest; none is sufficient alone:

  1. read time   `ensure_fresh` (before a request's read transaction): a stale link is re-verified with a short timeout.
                 ALLOWED renews it; DENIED revokes it (the next lookup is the same 404 as an unknown repository); INCONCLUSIVE
                 (GitHub unreachable, credentials missing) keeps it only until AUTH_MAX_STALE.
                 `authorize_repository` enforces revoked_at / AUTH_MAX_STALE / access_state itself, with no network, so the
                 bound holds even if a caller forgets to call `ensure_fresh`.
  2. login       `reconcile_user`: the user's links are re-derived from GitHub at every sign-in.
  3. webhooks    `on_installation_event` / `on_repository_event`: accelerators only; they revoke or mark stale, and are never
                 the sole source of truth.
  4. periodic    `reconcile_installation` (the RECONCILE_INSTALLATION job): compares the installation's repositories with ours.

Per-user verification (decision D-1). The installation token proves the APP can still reach a repository, not that this USER can.
Under the present access model (a user is linked only through an installation whose account id equals their own GitHub id, type
User; organisation installations are unsupported) the installation account IS the user, so verifying the installation and the
repository's presence in it is exactly the per-user check. GitHub's collaborator-permission endpoint
(`GET /repos/{owner}/{repo}/collaborators/{username}/permission`) exists, but whether an installation token may call it, and what
it returns for a non-collaborator, was not confirmed from GitHub's documentation, so it is NOT relied upon. Organisation support
(users who are collaborators, not owners) must settle that first; until then it cannot be detected that a user was removed from a
repository they do not own, because no such link can be created.

All timestamps are passed in (`now`), so tests use a fake clock; nothing here reads the wall clock except the default.
"""
from __future__ import annotations

import enum
import json
import logging
import os
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional, Protocol

from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------------------------------- policy

def _seconds(name: str, default: int, low: int, high: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        raise RuntimeError(f"{name} must be an integer number of seconds") from None
    if not low <= value <= high:
        raise RuntimeError(f"{name} must be between {low} and {high} seconds")
    return value


def ttl() -> timedelta:
    return timedelta(seconds=_seconds("AUTH_TTL_SECONDS", 900, 30, 86_400))


def max_stale() -> timedelta:
    value = timedelta(seconds=_seconds("AUTH_MAX_STALE_SECONDS", 86_400, 60, 30 * 86_400))
    if value < ttl():
        raise RuntimeError("AUTH_MAX_STALE_SECONDS must not be shorter than AUTH_TTL_SECONDS")
    return value


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Verdict(enum.Enum):
    ALLOWED = "ALLOWED"
    DENIED = "DENIED"                   # GitHub definitively says the access is gone
    INCONCLUSIVE = "INCONCLUSIVE"       # could not tell (timeout, 5xx, rate limit, missing credentials)


@dataclass
class LinkCheck:
    verdict: Verdict
    reason: str = ""
    private: Optional[bool] = None      # visibility seen, when known
    owner: Optional[bool] = None        # GitHub showed the repository owned by this user's own account (True) or by another
                                        # account (False); None = not seen. The only source of the OWNER role (role_for).


@dataclass
class InstallationView:
    state: str                          # ACTIVE | SUSPENDED | DELETED | UNKNOWN (could not tell)
    account_id: Optional[int] = None
    account_login: Optional[str] = None
    account_type: Optional[str] = None
    repos: Optional[dict[int, dict]] = None      # github repo id -> {"private": bool, "full_name": str, "default_branch": str}; None = not listed


class Verifier(Protocol):
    def check_link(self, *, installation_id: Optional[int], github_repo_id: int, github_user_id: int) -> LinkCheck: ...
    def installation_view(self, installation_id: int) -> InstallationView: ...


# ---------------------------------------------------------------------------------------------------- audit and transitions

def audit(db: Session, event: str, *, user_id=None, repo_id=None, installation_id=None, source=None, reason=None, detail=None, now=None) -> None:
    db.execute(text("""INSERT INTO access_events (at, event, user_id, repo_id, installation_id, source, reason, detail)
                       VALUES (:at, :e, :u, :r, :i, :s, :why, CAST(:d AS jsonb))"""),
               {"at": now or utcnow(), "e": event, "u": user_id, "r": repo_id, "i": installation_id, "s": source,
                "why": (reason or "")[:300] or None, "d": json.dumps(detail or {})})


def role_for(owner: Optional[bool]) -> Optional[str]:
    """
    The link role GitHub's answer supports: OWNER only when GitHub showed the repository owned by the user's own account (the
    repository's owner id equals the user's GitHub id), MEMBER when it showed another owner, None (keep the stored role) when
    ownership was not seen. Collaborator or admin permissions are not seen with the app's credentials, so they never give OWNER.
    """
    if owner is None:
        return None
    return "OWNER" if owner else "MEMBER"


def _set_role(db: Session, user_id, repo_id, role: Optional[str], *, source: str, now: datetime) -> None:
    """Apply a verified role to an existing link; audits a change. No-op for None."""
    if role is None:
        return
    old = db.execute(text("SELECT role FROM user_repositories WHERE user_id = :u AND repo_id = :r FOR UPDATE"),
                     {"u": user_id, "r": repo_id}).scalar()
    if old is not None and old != role:
        db.execute(text("UPDATE user_repositories SET role = :role WHERE user_id = :u AND repo_id = :r"),
                   {"role": role, "u": user_id, "r": repo_id})
        audit(db, "ROLE_CHANGED", user_id=user_id, repo_id=repo_id, source=source, detail={"from": old, "to": role}, now=now)


def grant(db: Session, user_id, repo_id, *, role: Optional[str] = None, source: str = "CLONE", now: datetime | None = None) -> None:
    """
    Create or renew a link (clone, refresh, login). Re-granting also clears an earlier revocation: the verification just passed.
    `role` is the role the verification supports (role_for): None keeps an existing link's role and creates a new one as MEMBER.
    """
    now = now or utcnow()
    db.execute(text("""INSERT INTO user_repositories (user_id, repo_id, role, verified_at, source, revoked_at)
                       VALUES (:u, :r, 'MEMBER', :n, :s, NULL)
                       ON CONFLICT (user_id, repo_id) DO UPDATE SET verified_at = :n, source = :s, revoked_at = NULL"""),
               {"u": user_id, "r": repo_id, "n": now, "s": source})
    _set_role(db, user_id, repo_id, role, source=source, now=now)
    db.execute(text("UPDATE repositories SET access_state = 'ACTIVE' WHERE repo_id = :r AND access_state <> 'ACTIVE'"), {"r": repo_id})


def revoke(db: Session, *, user_id=None, repo_id=None, installation_id=None, reason: str, source: str, now: datetime | None = None) -> int:
    """Revoke every still-active link matching the filters (at least one). Returns the number revoked. Does not commit."""
    if user_id is None and repo_id is None and installation_id is None:
        raise ValueError("revoke() needs a filter")
    now = now or utcnow()
    rows = db.execute(text("""
        UPDATE user_repositories ur SET revoked_at = :n, source = :s
        FROM repositories r
        WHERE r.repo_id = ur.repo_id AND ur.revoked_at IS NULL
          AND (CAST(:u AS uuid) IS NULL OR ur.user_id = :u)
          AND (CAST(:r AS uuid) IS NULL OR ur.repo_id = :r)
          AND (CAST(:i AS bigint) IS NULL OR r.installation_id = :i)
        RETURNING ur.user_id, ur.repo_id"""),
        {"n": now, "s": source, "u": user_id, "r": repo_id, "i": installation_id}).all()
    for u, r in rows:
        audit(db, "REVOKED", user_id=u, repo_id=r, installation_id=installation_id, source=source, reason=reason, now=now)
    return len(rows)


def pause_repository(db: Session, repo_id, *, reason: str, source: str, now: datetime | None = None) -> None:
    """No valid link or installation remains: stop indexing (queued jobs are cancelled), keep the data for the grace period."""
    now = now or utcnow()
    changed = db.execute(text("UPDATE repositories SET access_state = 'REVOKED' WHERE repo_id = :r AND access_state <> 'REVOKED'"), {"r": repo_id}).rowcount
    db.execute(text("UPDATE index_jobs SET status = 'SUPERSEDED', finished_at = clock_timestamp() WHERE repo_id = :r AND status = 'QUEUED'"), {"r": repo_id})
    if changed:
        audit(db, "REPO_PAUSED", repo_id=repo_id, source=source, reason=reason, now=now)


def mark_stale(db: Session, *, repo_id=None, installation_id=None, source: str = "WEBHOOK", now: datetime | None = None) -> int:
    """Make the next read re-verify (webhook accelerator): verified_at is moved before the TTL window, MAX_STALE still applies."""
    now = now or utcnow()
    cutoff = now - ttl() - timedelta(seconds=1)
    n = db.execute(text("""
        UPDATE user_repositories ur SET verified_at = LEAST(ur.verified_at, :c)
        FROM repositories r WHERE r.repo_id = ur.repo_id AND ur.revoked_at IS NULL
          AND (CAST(:r AS uuid) IS NULL OR ur.repo_id = :r) AND (CAST(:i AS bigint) IS NULL OR r.installation_id = :i)"""),
        {"c": cutoff, "r": repo_id, "i": installation_id}).rowcount
    if n:
        audit(db, "MARKED_STALE", repo_id=repo_id, installation_id=installation_id, source=source, now=now)
    return n


# ---------------------------------------------------------------------------------------------------- 1. read time

def ensure_fresh(db: Session, user_id: uuid.UUID, github_repo_id: int, verifier: Verifier, *, now: datetime | None = None) -> str:
    """
    Re-verify the link if it is older than AUTH_TTL. Commits. Returns FRESH | RENEWED | REVOKED | KEPT_STALE | NO_LINK.
    It never raises for a GitHub failure: INCONCLUSIVE keeps the link, and `authorize_repository` enforces AUTH_MAX_STALE.
    """
    now = now or utcnow()
    row = db.execute(text("""
        SELECT ur.verified_at, ur.revoked_at, r.repo_id, r.installation_id, u.github_id
        FROM user_repositories ur JOIN repositories r ON r.repo_id = ur.repo_id JOIN users u ON u.user_id = ur.user_id
        WHERE ur.user_id = :u AND r.github_repo_id = :g"""), {"u": user_id, "g": github_repo_id}).first()
    if row is None or row.revoked_at is not None:
        db.rollback()
        return "NO_LINK"
    if now - row.verified_at < ttl():
        db.rollback()
        return "FRESH"
    check = _safe_check(verifier, row.installation_id, github_repo_id, row.github_id)
    if check.verdict is Verdict.ALLOWED:
        db.execute(text("UPDATE user_repositories SET verified_at = :n, source = 'READ' WHERE user_id = :u AND repo_id = :r"),
                   {"n": now, "u": user_id, "r": row.repo_id})
        _set_role(db, user_id, row.repo_id, role_for(check.owner), source="READ", now=now)
        if check.private is not None:
            db.execute(text("UPDATE repositories SET visibility = :v WHERE repo_id = :r"), {"v": "private" if check.private else "public", "r": row.repo_id})
        db.commit()
        return "RENEWED"
    if check.verdict is Verdict.DENIED:
        revoke(db, user_id=user_id, repo_id=row.repo_id, reason=check.reason or "access no longer granted", source="READ", now=now)
        db.commit()
        return "REVOKED"
    audit(db, "CHECK_INCONCLUSIVE", user_id=user_id, repo_id=row.repo_id, source="READ", reason=check.reason, now=now)
    db.commit()
    return "KEPT_STALE"


def _safe_check(verifier: Verifier, installation_id, github_repo_id, github_user_id) -> LinkCheck:
    try:
        return verifier.check_link(installation_id=installation_id, github_repo_id=github_repo_id, github_user_id=github_user_id)
    except Exception as exc:                                    # noqa: BLE001 - a verifier fault is "could not tell", never "allowed"
        logger.warning("authorization check failed: %s", type(exc).__name__)
        return LinkCheck(Verdict.INCONCLUSIVE, f"{type(exc).__name__}")


# ---------------------------------------------------------------------------------------------------- 2. login

def reconcile_user(db: Session, user_id: uuid.UUID, verifier: Verifier, *, now: datetime | None = None, limit: int = 100) -> dict:
    """Sign-in: verify each of the user's active links now (not only stale ones). Commits. Returns counts."""
    now = now or utcnow()
    links = db.execute(text("""
        SELECT r.repo_id, r.github_repo_id, r.installation_id, u.github_id FROM user_repositories ur
        JOIN repositories r ON r.repo_id = ur.repo_id JOIN users u ON u.user_id = ur.user_id
        WHERE ur.user_id = :u AND ur.revoked_at IS NULL ORDER BY ur.verified_at LIMIT :l"""), {"u": user_id, "l": limit}).all()
    out = {"renewed": 0, "revoked": 0, "inconclusive": 0}
    for link in links:
        check = _safe_check(verifier, link.installation_id, link.github_repo_id, link.github_id)
        if check.verdict is Verdict.ALLOWED:
            db.execute(text("UPDATE user_repositories SET verified_at = :n, source = 'LOGIN' WHERE user_id = :u AND repo_id = :r"),
                       {"n": now, "u": user_id, "r": link.repo_id})
            _set_role(db, user_id, link.repo_id, role_for(check.owner), source="LOGIN", now=now)
            out["renewed"] += 1
        elif check.verdict is Verdict.DENIED:
            revoke(db, user_id=user_id, repo_id=link.repo_id, reason=check.reason or "access no longer granted", source="LOGIN", now=now)
            out["revoked"] += 1
        else:
            out["inconclusive"] += 1
    db.commit()
    return out


# ---------------------------------------------------------------------------------------------------- 3. webhooks (accelerators)

def on_installation_event(db: Session, installation_id: int, action: str, *, now: datetime | None = None) -> str:
    """`installation`: deleted / suspend revoke at once; unsuspend and the rest only mark links stale. Flush-only (the caller commits)."""
    now = now or utcnow()
    if action in ("deleted", "suspend"):
        n = revoke(db, installation_id=installation_id, reason=f"installation {action}", source="WEBHOOK", now=now)
        _set_installation(db, installation_id, "DELETED" if action == "deleted" else "SUSPENDED", now)
        for (repo_id,) in db.execute(text("SELECT repo_id FROM repositories WHERE installation_id = :i"), {"i": installation_id}).all():
            pause_repository(db, repo_id, reason=f"installation {action}", source="WEBHOOK", now=now)
        return f"REVOKED:{n}"
    if action == "unsuspend":
        _set_installation(db, installation_id, "ACTIVE", now)
        db.execute(text("UPDATE repositories SET access_state = 'ACTIVE' WHERE installation_id = :i"), {"i": installation_id})
        audit(db, "UNSUSPENDED", installation_id=installation_id, source="WEBHOOK", now=now)
        return "UNSUSPENDED"
    return f"MARKED:{mark_stale(db, installation_id=installation_id, now=now)}"


def on_repositories_removed(db: Session, installation_id: int, github_repo_ids: list[int], *, now: datetime | None = None) -> int:
    """`installation_repositories` (removed): the app lost access to those repositories."""
    now = now or utcnow()
    n = 0
    for gid in github_repo_ids:
        repo_id = db.scalar(text("SELECT repo_id FROM repositories WHERE github_repo_id = :g AND installation_id = :i"), {"g": gid, "i": installation_id})
        if repo_id is not None:
            n += revoke(db, repo_id=repo_id, reason="repository removed from the installation", source="WEBHOOK", now=now)
            pause_repository(db, repo_id, reason="repository removed from the installation", source="WEBHOOK", now=now)
    return n


def on_repository_event(db: Session, github_repo_id: int, action: str, *, now: datetime | None = None) -> str:
    """`repository` (privatized, deleted, transferred, ...): revoke on deletion, re-verify everyone else at their next read."""
    now = now or utcnow()
    repo_id = db.scalar(text("SELECT repo_id FROM repositories WHERE github_repo_id = :g"), {"g": github_repo_id})
    if repo_id is None:
        return "UNKNOWN_REPO"
    if action == "deleted":
        n = revoke(db, repo_id=repo_id, reason="repository deleted", source="WEBHOOK", now=now)
        pause_repository(db, repo_id, reason="repository deleted", source="WEBHOOK", now=now)
        return f"REVOKED:{n}"
    if action in ("privatized", "publicized", "transferred", "renamed", "edited", "archived", "unarchived"):
        return f"MARKED:{mark_stale(db, repo_id=repo_id, now=now)}"
    return "IGNORED"


def _set_installation(db: Session, installation_id: int, state: str, now: datetime, view: InstallationView | None = None) -> None:
    db.execute(text("""
        INSERT INTO github_installations (installation_id, account_id, account_login, account_type, state, checked_at, updated_at)
        VALUES (:i, :a, :l, :t, :s, :n, :n)
        ON CONFLICT (installation_id) DO UPDATE SET state = :s, checked_at = :n, updated_at = :n,
            account_id = COALESCE(:a, github_installations.account_id), account_login = COALESCE(:l, github_installations.account_login),
            account_type = COALESCE(:t, github_installations.account_type)"""),
        {"i": installation_id, "a": view.account_id if view else None, "l": view.account_login if view else None,
         "t": view.account_type if view else None, "s": state, "n": now})


# ---------------------------------------------------------------------------------------------------- 4. reconciliation

def reconcile_installation(db: Session, installation_id: int, verifier: Verifier, *, now: datetime | None = None) -> dict:
    """
    The RECONCILE_INSTALLATION job. Installation gone or suspended: every dependent link is revoked and the repositories are paused.
    Otherwise: a repository that is no longer listed loses its links; visibility and names are refreshed; a repository that is
    listed again after a revocation is un-paused (its links return when a user clones or signs in again). Commits.
    """
    now = now or utcnow()
    try:
        view = verifier.installation_view(installation_id)
    except Exception as exc:                                    # noqa: BLE001
        logger.warning("reconcile %s: %s", installation_id, type(exc).__name__)
        view = InstallationView("UNKNOWN")
    out = {"state": view.state, "revoked": 0, "paused": 0, "updated": 0}
    if view.state == "UNKNOWN" or (view.state == "ACTIVE" and view.repos is None):
        audit(db, "RECONCILE_INCONCLUSIVE", installation_id=installation_id, source="RECONCILE", now=now)
        db.commit()
        return out
    _set_installation(db, installation_id, view.state, now, view)
    mine = db.execute(text("SELECT repo_id, github_repo_id, access_state FROM repositories WHERE installation_id = :i"), {"i": installation_id}).all()
    if view.state in ("DELETED", "SUSPENDED"):
        out["revoked"] = revoke(db, installation_id=installation_id, reason=f"installation {view.state.lower()}", source="RECONCILE", now=now)
        for r in mine:
            pause_repository(db, r.repo_id, reason=f"installation {view.state.lower()}", source="RECONCILE", now=now)
            out["paused"] += 1
    else:
        listed = view.repos or {}
        for r in mine:
            info = listed.get(r.github_repo_id)
            if info is None:
                out["revoked"] += revoke(db, repo_id=r.repo_id, reason="repository no longer in the installation", source="RECONCILE", now=now)
                pause_repository(db, r.repo_id, reason="repository no longer in the installation", source="RECONCILE", now=now)
                out["paused"] += 1
                continue
            db.execute(text("""UPDATE repositories SET visibility = :v, default_branch = COALESCE(:b, default_branch),
                               full_name = COALESCE(:f, full_name), access_state = 'ACTIVE' WHERE repo_id = :r"""),
                       {"v": "private" if info.get("private") else "public", "b": info.get("default_branch"), "f": info.get("full_name"), "r": r.repo_id})
            out["updated"] += 1
    audit(db, "RECONCILED", installation_id=installation_id, source="RECONCILE", detail=out, now=now)
    db.commit()
    return out


def installation_ids(db: Session) -> list[tuple[int, uuid.UUID]]:
    """(installation id, a repository of it) for every installation we know: the queue keys jobs by repository."""
    return [(r.installation_id, r.repo_id) for r in db.execute(text(
        "SELECT installation_id, min(repo_id::text)::uuid AS repo_id FROM repositories WHERE installation_id IS NOT NULL GROUP BY installation_id")).all()]


def schedule_reconciliation(db: Session, *, now: datetime | None = None, every: timedelta = timedelta(hours=1)) -> int:
    """Enqueue one RECONCILE_INSTALLATION per installation unless one ran or is queued within `every`. Reuses the durable queue."""
    from app.indexing import queue
    now = now or utcnow()
    n = 0
    for installation_id, repo_id in installation_ids(db):
        lane = f"INSTALL:{installation_id}"
        recent = db.scalar(text("""SELECT 1 FROM index_jobs WHERE kind = 'RECONCILE_INSTALLATION' AND lane = :l
                                   AND (status IN ('QUEUED','RUNNING') OR created_at > clock_timestamp() - make_interval(secs => :s)) LIMIT 1"""),
                           {"l": lane, "s": every.total_seconds()})
        if recent:
            continue
        queue.enqueue(db, repo_id, "RECONCILE_INSTALLATION", lane=lane, payload={"installation_id": installation_id}, priority=200)
        n += 1
    db.commit()
    return n
