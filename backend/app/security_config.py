"""
Deployment-sensitive security settings, resolved from the environment and validated fail-closed.

Rule of thumb: the only relaxed configuration is a frontend served from local plain HTTP (localhost, 127.0.0.1, ::1).
Anything else is treated as a real deployment, where cookies must be Secure and CORS origins must be explicit.
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from urllib.parse import urlsplit

DEFAULT_FRONTEND_URL = "http://localhost:5173"
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


class ConfigError(RuntimeError):
    """The environment asks for an insecure or malformed configuration; the app refuses to start."""


def _env(environ: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if environ is None else environ


def _is_local_host(host: str | None) -> bool:
    return bool(host) and (host in _LOCAL_HOSTS or host.endswith(".localhost"))


def frontend_url(environ: Mapping[str, str] | None = None) -> str:
    return _env(environ).get("FRONTEND_URL", DEFAULT_FRONTEND_URL).strip().rstrip("/")


def is_local_http_frontend(environ: Mapping[str, str] | None = None) -> bool:
    parts = urlsplit(frontend_url(environ))
    return parts.scheme == "http" and _is_local_host(parts.hostname)


def cookie_secure(environ: Mapping[str, str] | None = None) -> bool:
    """
    Value of the `Secure` attribute for the session and OAuth-state cookies.

    Secure unless the frontend is local plain HTTP. `COOKIE_SECURE=false` is honoured only in that local case; in any
    other deployment it is a configuration error instead of a silent downgrade.
    """
    env = _env(environ)
    local = is_local_http_frontend(env)
    raw = env.get("COOKIE_SECURE")
    if raw is None or raw.strip() == "":
        return not local
    value = raw.strip().lower()
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        if not local:
            raise ConfigError(
                "COOKIE_SECURE=false is only allowed when FRONTEND_URL is local plain HTTP "
                f"(got FRONTEND_URL={frontend_url(env)!r}); session cookies must be Secure outside local development"
            )
        return False
    raise ConfigError(f"COOKIE_SECURE must be true or false, got {raw!r}")


def _normalise_origin(raw: str) -> str:
    origin = raw.strip().rstrip("/")
    if origin == "*" or "*" in origin:
        raise ConfigError(
            "ALLOWED_ORIGINS must not contain wildcards: the API sends credentialed (cookie) requests, and a wildcard "
            "origin with credentials would let any website act as the user"
        )
    parts = urlsplit(origin)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.path or parts.query or parts.fragment:
        raise ConfigError(f"ALLOWED_ORIGINS entry {raw!r} must be a bare origin like https://app.example.com")
    if parts.scheme == "http" and not _is_local_host(parts.hostname):
        raise ConfigError(f"ALLOWED_ORIGINS entry {raw!r} must use https (plain http is only allowed for localhost)")
    return f"{parts.scheme}://{parts.netloc}".lower()


def allowed_origins(environ: Mapping[str, str] | None = None) -> list[str]:
    """
    Explicit CORS allowlist from `ALLOWED_ORIGINS` (comma separated). When unset it is the frontend's own origin.
    Wildcards are rejected in every environment because the API is always used with credentials.
    """
    env = _env(environ)
    raw = env.get("ALLOWED_ORIGINS")
    items = [p for p in (raw.split(",") if raw else []) if p.strip()]
    if not items:
        items = [frontend_url(env)]
    result: list[str] = []
    for item in items:
        origin = _normalise_origin(item)
        if origin not in result:
            result.append(origin)
    return result


def validate(environ: Mapping[str, str] | None = None) -> None:
    """Raise ConfigError for any insecure setting. Called at import of the application."""
    cookie_secure(environ)
    allowed_origins(environ)
