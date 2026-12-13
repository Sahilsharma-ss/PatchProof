"""
Read one pull request from GitHub with the app's own credentials (synchronous, short timeouts). Used by a manual review request
for a pull request that has no `pr_states` row yet (opened before migration 0018): its state is verified on GitHub, never taken
from the browser. The installation token is scoped to the one repository and is not stored.
"""
from __future__ import annotations

import httpx

API = "https://api.github.com"
TIMEOUT = httpx.Timeout(5.0, connect=3.0)
_HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}


class PullRequestNotFound(Exception):
    """GitHub answered 404: no such pull request in the repository, or the installation cannot see it."""


class GitHubUnavailable(Exception):
    """No definitive answer (timeout, 5xx, 401/403, rate limit, missing credentials)."""


def fetch_pull_request(installation_id: int, github_repo_id: int, number: int, *, client: httpx.Client | None = None,
                       jwt_factory=None) -> dict:
    if installation_id is None:
        raise GitHubUnavailable("no installation is recorded for the repository")
    try:
        if jwt_factory is None:
            from app.services.github_app import generate_app_jwt as jwt_factory      # loads the credentials; fails if missing
        http = client or httpx.Client(timeout=TIMEOUT)
        try:
            r = http.post(f"{API}/app/installations/{int(installation_id)}/access_tokens",
                          headers={**_HEADERS, "Authorization": f"Bearer {jwt_factory()}"},
                          json={"repository_ids": [int(github_repo_id)]})
            if r.status_code != 201:
                raise GitHubUnavailable(f"installation token request answered {r.status_code}")
            token = r.json().get("token")
            r = http.get(f"{API}/repositories/{int(github_repo_id)}/pulls/{int(number)}",
                         headers={**_HEADERS, "Authorization": f"Bearer {token}"})
        finally:
            if client is None:
                http.close()
    except (httpx.HTTPError, RuntimeError, ValueError) as exc:
        raise GitHubUnavailable(type(exc).__name__) from exc
    if r.status_code == 404:
        raise PullRequestNotFound()
    if r.status_code != 200:
        raise GitHubUnavailable(f"GitHub answered {r.status_code}")
    return r.json()
