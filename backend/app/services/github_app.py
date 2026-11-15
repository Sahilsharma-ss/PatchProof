
import os
import time
import jwt
import httpx

from pathlib import Path
from dotenv import find_dotenv, load_dotenv

load_dotenv(find_dotenv())

GITHUB_API = "https://api.github.com"

APP_ID = os.getenv("GITHUB_APP_ID")
PRIVATE_KEY_PATH = os.getenv("GITHUB_PRIVATE_KEY_PATH")


def _resolve_private_key_path(path_str: str | None) -> Path | None:
    if not path_str:
        return None
    raw_path = Path(path_str)
    if raw_path.is_file():
        return raw_path.resolve()

    candidates = [
        Path(__file__).resolve().parents[2] / raw_path,  # backend / <path>
        Path(__file__).resolve().parents[3] / raw_path,  # workspace root / <path>
        Path.cwd() / raw_path,                           # current working dir / <path>
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()

    # Fallback: check for any .pem file inside backend/secrets or secrets/
    for folder in [
        Path(__file__).resolve().parents[2] / "secrets",
        Path(__file__).resolve().parents[3] / "secrets",
        Path.cwd() / "secrets",
    ]:
        if folder.is_dir():
            pem_files = list(folder.glob("*.pem"))
            if pem_files:
                return pem_files[0].resolve()

    return None


def get_private_key() -> str:
    global PRIVATE_KEY
    if PRIVATE_KEY:
        return PRIVATE_KEY

    resolved_path = _resolve_private_key_path(PRIVATE_KEY_PATH)
    if resolved_path and resolved_path.is_file():
        with open(resolved_path, "r", encoding="utf-8") as key_file:
            PRIVATE_KEY = key_file.read()
        return PRIVATE_KEY

    raise RuntimeError(
        f"GitHub private key not found. Configured path: '{PRIVATE_KEY_PATH}'. "
        "Please place your GitHub App private key (.pem) in 'backend/secrets/' or update GITHUB_PRIVATE_KEY_PATH in .env."
    )


PRIVATE_KEY: str | None = None
_initial_key_path = _resolve_private_key_path(PRIVATE_KEY_PATH)
if _initial_key_path and _initial_key_path.is_file():
    try:
        with open(_initial_key_path, "r", encoding="utf-8") as key_file:
            PRIVATE_KEY = key_file.read()
    except Exception as e:
        print(f"[WARNING] Could not read GitHub private key at {_initial_key_path}: {e}")
else:
    print(
        f"[INFO] GitHub private key not found at configured path '{PRIVATE_KEY_PATH}'. "
        "Server started. GitHub App endpoints will require a valid .pem key in 'backend/secrets/'."
    )


def generate_app_jwt():
    if not APP_ID:
        raise RuntimeError("GITHUB_APP_ID is missing from .env")

    private_key = get_private_key()
    now = int(time.time())

    payload = {
        "iat": now - 60,
        "exp": now + (9 * 60),
        "iss": APP_ID
    }

    return jwt.encode(
        payload,
        private_key,
        algorithm="RS256"
    )


async def get_installations():
    app_jwt = generate_app_jwt()

    headers = {
        "Authorization": f"Bearer {app_jwt}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"
    }

    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.get(
            f"{GITHUB_API}/app/installations",
            headers=headers
        )

        response.raise_for_status()

        return response.json()



async def create_installation_token(
    installation_id: int,
    repository_ids: list[int] | None = None
):
    app_jwt = generate_app_jwt()

    headers = {
        "Authorization": f"Bearer {app_jwt}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"
    }

    payload = {}

    if repository_ids:
        payload["repository_ids"] = repository_ids

    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.post(
            f"{GITHUB_API}/app/installations/{installation_id}/access_tokens",
            headers=headers,
            json=payload
        )

        response.raise_for_status()

        return response.json()

async def get_user_installation_repositories(github_username: str):
    """
    Fetch repositories accessible through PatchProof installations
    belonging to the authenticated GitHub user.
    """

    app_jwt = generate_app_jwt()

    app_headers = {
        "Authorization": f"Bearer {app_jwt}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"
    }

    all_repositories = []

    async with httpx.AsyncClient(timeout=30.0) as client:

        # Get installations of this GitHub App.
        installations_response = await client.get(
            f"{GITHUB_API}/app/installations",
            headers=app_headers,
            params={"per_page": 100}
        )

        installations_response.raise_for_status()

        installations = installations_response.json()

        # Filter installations by GitHub account.
        user_installations = [
            installation
            for installation in installations
            if installation.get("account", {}).get("login", "").lower()
            == github_username.lower()
        ]

        if not user_installations:
            return []

        # Fetch repositories from matching installations.
        for installation in user_installations:

            installation_id = installation["id"]

            token_data = await create_installation_token(
                installation_id
            )

            installation_token = token_data["token"]

            installation_headers = {
                "Authorization": f"Bearer {installation_token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28"
            }

            page = 1

            while True:

                repo_response = await client.get(
                    f"{GITHUB_API}/installation/repositories",
                    headers=installation_headers,
                    params={
                        "per_page": 100,
                        "page": page
                    }
                )

                repo_response.raise_for_status()

                repo_data = repo_response.json()
                repo_list = repo_data.get("repositories", [])

                for repo in repo_list:
                    all_repositories.append({
                        "id": repo["id"],
                        "name": repo["name"],
                        "full_name": repo["full_name"],
                        "private": repo["private"],
                        "description": repo.get("description"),
                        "language": repo.get("language"),
                        "default_branch": repo.get("default_branch"),
                        "html_url": repo["html_url"],
                        "installation_id": installation_id
                    })

                if len(repo_list) < 100:
                    break

                page += 1

    return all_repositories
