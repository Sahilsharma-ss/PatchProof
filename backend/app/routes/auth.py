import logging

import os
import hmac

import httpx
from dotenv import load_dotenv
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse, JSONResponse
from sqlalchemy.orm import Session

from app import security_config
from app.deps import SESSION_COOKIE, current_user, get_db
from app.services.oauth_state import OAuthStateStore
from app.services.session_store import create_session, delete_session, upsert_user
from database.connection import SessionLocal
from database.models.user import User

load_dotenv()

router = APIRouter(prefix="/api/auth", tags=["Authentication"])

GITHUB_CLIENT_ID = os.getenv("GITHUB_CLIENT_ID")
GITHUB_CLIENT_SECRET = os.getenv("GITHUB_CLIENT_SECRET")
GITHUB_CALLBACK_URL = os.getenv(
    "GITHUB_CALLBACK_URL",
    "http://localhost:8000/api/auth/github/callback"
)
FRONTEND_URL = security_config.frontend_url()

# OAuth "state" values for the login redirect: bounded, expiring, single-use (see services/oauth_state.py).
oauth_states = OAuthStateStore()


def _cookie_secure() -> bool:
    return security_config.cookie_secure()


def _reconcile_links(db, user_id) -> None:
    """Sign-in re-derives the user's repository links from GitHub (docs/23 section 10, mechanism 2). Never blocks or fails a login."""
    try:
        from app.authz import freshness, hook
        freshness.reconcile_user(db, user_id, hook.get_verifier())
    except Exception:                                           # noqa: BLE001 - the read-time check and MAX_STALE still bound access
        db.rollback()
        logging.getLogger(__name__).warning("login-time link reconciliation failed", exc_info=True)


def _start_session(github_user: dict) -> str:
    """Create/refresh the user and a login session; returns the cookie token."""
    with SessionLocal() as db:
        user = upsert_user(
            db,
            github_id=github_user["id"],
            login=github_user["login"],
            avatar_url=github_user.get("avatar_url"),
            email=github_user.get("email"),
        )
        token = create_session(db, user)
        db.commit()
        _reconcile_links(db, user.user_id)
        return token


@router.get("/github/login")
async def github_login():
    if not GITHUB_CLIENT_ID:
        raise HTTPException(
            status_code=500,
            detail="GITHUB_CLIENT_ID is not configured"
        )

    state = oauth_states.issue()

    authorization_url = (
        "https://github.com/login/oauth/authorize"
        f"?client_id={GITHUB_CLIENT_ID}"
        f"&redirect_uri={GITHUB_CALLBACK_URL}"
        f"&state={state}"
    )

    response = RedirectResponse(authorization_url)

    response.set_cookie(
        key="oauth_state",
        value=state,
        httponly=True,
        secure=_cookie_secure(),
        samesite="lax",
        max_age=600
    )

    return response


@router.get("/github/callback")
async def github_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None
):
    if error:
        raise HTTPException(
            status_code=400,
            detail=f"GitHub authorization failed: {error}"
        )

    if not code or not state:
        raise HTTPException(
            status_code=400,
            detail="Missing authorization code or state"
        )

    cookie_state = request.cookies.get("oauth_state")

    # The cookie must match, and the state must be one we issued, unexpired and not yet used (consumed atomically).
    if (
        not cookie_state
        or not hmac.compare_digest(cookie_state.encode(), state.encode())
        or not oauth_states.consume(state)
    ):
        raise HTTPException(
            status_code=400,
            detail="Invalid or expired OAuth state"
        )

    if not GITHUB_CLIENT_SECRET:
        raise HTTPException(
            status_code=500,
            detail="GITHUB_CLIENT_SECRET is not configured"
        )

    async with httpx.AsyncClient(timeout=20.0) as client:

        # Exchange authorization code for a GitHub user access token.
        token_response = await client.post(
            "https://github.com/login/oauth/access_token",
            headers={
                "Accept": "application/json"
            },
            data={
                "client_id": GITHUB_CLIENT_ID,
                "client_secret": GITHUB_CLIENT_SECRET,
                "code": code,
                "redirect_uri": GITHUB_CALLBACK_URL
            }
        )

        if token_response.status_code != 200:
            raise HTTPException(
                status_code=502,
                detail="GitHub token exchange failed"
            )

        token_data = token_response.json()
        access_token = token_data.get("access_token")

        if not access_token:
            raise HTTPException(
                status_code=502,
                detail=token_data.get(
                    "error_description",
                    "GitHub did not return an access token"
                )
            )

        # Fetch the authenticated GitHub user.
        user_response = await client.get(
            "https://api.github.com/user",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28"
            }
        )

        if user_response.status_code != 200:
            raise HTTPException(
                status_code=502,
                detail="Could not retrieve GitHub user profile"
            )

        github_user = user_response.json()

    # Create an opaque application session in the database. The GitHub user
    # access token is not kept: nothing uses it after this point.
    session_id = await run_in_threadpool(_start_session, github_user)

    response = RedirectResponse(
        url=f"{FRONTEND_URL}/dashboard",
        status_code=303
    )

    response.delete_cookie("oauth_state")

    response.set_cookie(
        key="patchproof_session",
        value=session_id,
        httponly=True,
        secure=_cookie_secure(),
        samesite="lax",
        max_age=86400,
        path="/"
    )

    return response


@router.get("/me")
def get_current_user(user: User = Depends(current_user)):
    return {
        "authenticated": True,
        "user": {
            "id": user.github_id,
            "login": user.github_username,
            "name": user.github_username,
            "avatar_url": user.avatar_url
        }
    }


@router.post("/logout")
def logout(request: Request, db: Session = Depends(get_db)):
    delete_session(db, request.cookies.get(SESSION_COOKIE))
    db.commit()

    response = JSONResponse({
        "message": "Logged out successfully"
    })

    response.delete_cookie(
        key="patchproof_session",
        path="/"
    )

    return response
