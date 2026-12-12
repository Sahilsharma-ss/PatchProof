"""
Pull request metadata from GitHub: what the author says the change is for (title, description, commit messages).

    meta = fetch_pr_metadata(db, access, 42)          # PrMetadataResult: .metadata or .error, never raises for GitHub trouble

The knowledge base stores code facts only; the intent of a change lives on GitHub. It is read when a review context is built
(not stored), so an edited title or description is always current and no table or migration is needed.

Rules:
  * Read with an installation token scoped to this one repository (the same helper the worker uses), never a user token.
  * Everything here is written by the pull request's author: untrusted text. Renderers must fence it like code.
  * Bounded: the description and each commit message are cut to a size limit and the cut is reported; at most
    MAX_COMMITS commit messages are read.
  * Fail soft: GitHub being slow, down or refusing gives `error` (a stable code) and no metadata; the review context is still
    built from the knowledge base. `head_matches_layer` says whether GitHub's head is the commit the layer analysed.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Callable, Optional

import httpx
from sqlalchemy import select

from .access import RepoAccess
from .schemas import _Model

GITHUB_API = "https://api.github.com"
TIMEOUT_SECONDS = 10.0
MAX_BODY_CHARS = 4_000
MAX_COMMITS = 20
MAX_COMMIT_MESSAGE_CHARS = 500


class PrCommit(_Model):
    sha: str
    message: str
    message_truncated: bool = False


class PrMetadata(_Model):
    title: str
    body: str = ""                                 # the description; "" when the author wrote none
    body_truncated: bool = False
    author: Optional[str] = None
    state: Optional[str] = None                    # open | closed
    draft: bool = False
    base_ref: Optional[str] = None                 # target branch
    head_ref: Optional[str] = None                 # source branch
    head_sha: Optional[str] = None                 # GitHub's current head (may be newer than the analysed one)
    html_url: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    commits: list[PrCommit] = []
    commits_total: int = 0                         # GitHub's count; > len(commits) when cut
    head_matches_layer: Optional[bool] = None      # None when the layer's head is unknown


class PrMetadataResult(_Model):
    metadata: Optional[PrMetadata] = None
    error: Optional[str] = None                    # NO_INSTALLATION | GITHUB_NOT_FOUND | GITHUB_UNAVAILABLE


def _cut(text: str | None, limit: int) -> tuple[str, bool]:
    text = (text or "").replace("\r\n", "\n").strip()
    return (text, False) if len(text) <= limit else (text[:limit].rstrip(), True)


def _default_token(installation_id: int, github_repo_id: int) -> str:
    from app.services.github_app import create_installation_token
    return asyncio.run(create_installation_token(installation_id, [github_repo_id]))["token"]


def parse_metadata(pr: dict, commits: list[dict], layer_head_sha: str | None) -> PrMetadata:
    """GitHub's JSON for a pull request and its commits -> PrMetadata (pure, for tests)."""
    body, body_cut = _cut(pr.get("body"), MAX_BODY_CHARS)
    out = []
    for c in commits[:MAX_COMMITS]:
        msg, cut = _cut((c.get("commit") or {}).get("message"), MAX_COMMIT_MESSAGE_CHARS)
        out.append(PrCommit(sha=str(c.get("sha") or ""), message=msg, message_truncated=cut))
    head = (pr.get("head") or {}).get("sha")
    return PrMetadata(
        title=str(pr.get("title") or ""), body=body, body_truncated=body_cut, author=(pr.get("user") or {}).get("login"),
        state=pr.get("state"), draft=bool(pr.get("draft")), base_ref=(pr.get("base") or {}).get("ref"),
        head_ref=(pr.get("head") or {}).get("ref"), head_sha=head, html_url=pr.get("html_url"),
        created_at=pr.get("created_at"), updated_at=pr.get("updated_at"), commits=out,
        commits_total=int(pr.get("commits") or len(commits)),
        head_matches_layer=None if not (layer_head_sha and head) else head.lower() == layer_head_sha.lower())


def fetch_pr_metadata(db, access: RepoAccess, pr_number: int, *, layer_head_sha: str | None = None,
                      token_factory: Callable[[int, int], str] = _default_token,
                      http: Optional[httpx.Client] = None) -> PrMetadataResult:
    """Title, description and commit messages of one pull request of the access's repository. See the module docstring."""
    from database.models.repository import Repository
    access.assert_issued()
    installation_id = db.scalar(select(Repository.installation_id).where(Repository.repo_id == access.repo_id))
    if not installation_id:
        return PrMetadataResult(error="NO_INSTALLATION")
    own = http is None
    client = http or httpx.Client(timeout=TIMEOUT_SECONDS)
    try:
        token = token_factory(installation_id, access.github_repo_id)
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        base = f"{GITHUB_API}/repos/{access.full_name}/pulls/{int(pr_number)}"
        r = client.get(base, headers=headers)
        if r.status_code == 404:
            return PrMetadataResult(error="GITHUB_NOT_FOUND")
        r.raise_for_status()
        c = client.get(f"{base}/commits", headers=headers, params={"per_page": MAX_COMMITS})
        c.raise_for_status()
        return PrMetadataResult(metadata=parse_metadata(r.json(), c.json(), layer_head_sha))
    except (httpx.HTTPError, KeyError, ValueError, TypeError):
        return PrMetadataResult(error="GITHUB_UNAVAILABLE")    # the token or the API failed: the bundle goes on without it
    finally:
        if own:
            client.close()
