"""
The GitHub implementation of the authorization `Verifier` (synchronous, short timeouts, never raises for a GitHub failure).

What it checks, with the app's own credentials only (no user token is stored):
  * the installation exists (GET /app/installations/{id}; 404 = removed), is not suspended, and its account is a User whose id is
    the user's GitHub id (the access model of this version, see freshness.py, decision D-1);
  * the repository is still listed by the installation (GET /installation/repositories with an installation token, paginated).
    The listing is used rather than GET /repositories/{id}, which also answers for public repositories the installation lost.
Anything that is not a definitive answer (timeouts, 5xx, 401/403, rate limits, missing credentials) is INCONCLUSIVE, never ALLOWED.
"""
from __future__ import annotations

import logging
from typing import Optional

import httpx

from .freshness import InstallationView, LinkCheck, Verdict

logger = logging.getLogger(__name__)
API = "https://api.github.com"
TIMEOUT = httpx.Timeout(5.0, connect=3.0)
MAX_PAGES = 50                                                    # 5,000 repositories per installation


class GitHubVerifier:
    def __init__(self, *, client: httpx.Client | None = None, jwt_factory=None):
        self._client = client
        self._jwt_factory = jwt_factory

    # ---------------------------------------------------------------------------------------- http helpers
    def _http(self) -> httpx.Client:
        return self._client or httpx.Client(timeout=TIMEOUT)

    def _app_headers(self) -> dict:
        factory = self._jwt_factory
        if factory is None:
            from app.services.github_app import generate_app_jwt as factory        # imports the credentials; fails here if missing
        return {"Authorization": f"Bearer {factory()}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}

    def _get_installation(self, http, installation_id: int) -> InstallationView | None:
        """None = could not tell."""
        r = http.get(f"{API}/app/installations/{installation_id}", headers=self._app_headers())
        if r.status_code == 404:
            return InstallationView("DELETED")
        if r.status_code != 200:
            return None
        body = r.json()
        account = body.get("account") or {}
        state = "SUSPENDED" if body.get("suspended_at") else "ACTIVE"
        return InstallationView(state, account.get("id") if isinstance(account.get("id"), int) else None, account.get("login"), account.get("type"))

    def _token(self, http, installation_id: int) -> Optional[str]:
        r = http.post(f"{API}/app/installations/{installation_id}/access_tokens", headers=self._app_headers(), json={})
        return r.json().get("token") if r.status_code == 201 else None

    def _list(self, http, token: str, *, want: int | None = None) -> dict[int, dict] | None:
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        found: dict[int, dict] = {}
        for page in range(1, MAX_PAGES + 1):
            r = http.get(f"{API}/installation/repositories", headers=headers, params={"per_page": 100, "page": page})
            if r.status_code != 200:
                return None
            repos = r.json().get("repositories", [])
            for repo in repos:
                if isinstance(repo.get("id"), int):
                    owner_id = (repo.get("owner") or {}).get("id")
                    found[repo["id"]] = {"private": bool(repo.get("private")), "full_name": repo.get("full_name"), "default_branch": repo.get("default_branch"),
                                         "owner_id": owner_id if isinstance(owner_id, int) and not isinstance(owner_id, bool) else None}
            if want is not None and want in found:
                return found
            if len(repos) < 100:
                return found
        return None                                                # too many pages to be sure of absence

    # ---------------------------------------------------------------------------------------- Verifier
    def installation_view(self, installation_id: int) -> InstallationView:
        try:
            with self._http() as http:
                view = self._get_installation(http, installation_id)
                if view is None:
                    return InstallationView("UNKNOWN")
                if view.state != "ACTIVE":
                    return view
                token = self._token(http, installation_id)
                view.repos = self._list(http, token) if token else None
                return view
        except Exception as exc:                                    # noqa: BLE001
            logger.warning("installation view %s: %s", installation_id, type(exc).__name__)
            return InstallationView("UNKNOWN")

    def check_link(self, *, installation_id, github_repo_id: int, github_user_id: int) -> LinkCheck:
        if installation_id is None:
            return LinkCheck(Verdict.INCONCLUSIVE, "no installation recorded for the repository")
        try:
            with self._http() as http:
                view = self._get_installation(http, installation_id)
                if view is None:
                    return LinkCheck(Verdict.INCONCLUSIVE, "GitHub did not answer for the installation")
                if view.state == "DELETED":
                    return LinkCheck(Verdict.DENIED, "installation removed")
                if view.state == "SUSPENDED":
                    return LinkCheck(Verdict.DENIED, "installation suspended")
                if view.account_type != "User" or view.account_id != github_user_id:
                    return LinkCheck(Verdict.DENIED, "installation does not belong to this user")
                token = self._token(http, installation_id)
                if token is None:
                    return LinkCheck(Verdict.INCONCLUSIVE, "no installation token")
                repos = self._list(http, token, want=github_repo_id)
                if repos is None:
                    return LinkCheck(Verdict.INCONCLUSIVE, "could not list the installation's repositories")
                info = repos.get(github_repo_id)
                if info is None:
                    return LinkCheck(Verdict.DENIED, "repository no longer in the installation")
                owner_id = info.get("owner_id")                   # GitHub's own owner record of the repository, not its name
                return LinkCheck(Verdict.ALLOWED, "", private=info["private"],
                                 owner=None if owner_id is None else owner_id == github_user_id)
        except Exception as exc:                                    # noqa: BLE001
            return LinkCheck(Verdict.INCONCLUSIVE, type(exc).__name__)
