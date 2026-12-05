"""
Errors raised by the retrieval layer. Each carries a stable `code` and the HTTP status the
router maps it to, so agents (which never see HTTP) and the API describe failures the same way.
Messages are safe to show to a user: they never contain server paths, tokens or SQL.
"""
from __future__ import annotations


class RetrievalError(Exception):
    code = "RETRIEVAL_ERROR"
    http_status = 500

    def __init__(self, message: str, **details):
        super().__init__(message)
        self.message = message
        self.details = details

    def to_dict(self) -> dict:
        body = {"detail": self.message, "code": self.code}
        body.update(self.details)
        return body


class NotFound(RetrievalError):
    """Unknown, or not visible to this user. The two are deliberately indistinguishable."""
    code = "NOT_FOUND"
    http_status = 404


class InvalidArgument(RetrievalError):
    code = "INVALID_ARGUMENT"
    http_status = 422


class SnapshotNotReady(RetrievalError):
    """The snapshot has no published data yet (not started, building, failed)."""
    code = "SNAPSHOT_NOT_READY"
    http_status = 409

    def __init__(self, state: str):
        super().__init__(f"The repository snapshot is not ready ({state}).", state=state)


class SourceUnavailable(RetrievalError):
    """Git could not provide the content. `reason` says why; there is never a silent fallback."""
    code = "SOURCE_UNAVAILABLE"
    http_status = 409

    def __init__(self, reason: str, message: str | None = None):
        super().__init__(message or f"Source is unavailable ({reason}).", reason=reason)


class SourceTooLarge(RetrievalError):
    code = "SOURCE_TOO_LARGE"
    http_status = 413


class SourceNotText(RetrievalError):
    """The file is binary (or in an encoding that cannot be sliced by line)."""
    code = "SOURCE_NOT_TEXT"
    http_status = 415


class StaleOverlay(RetrievalError):
    """The pull request layer was built against a base that has since moved (or is not READY): it is never served."""
    code = "STALE_OVERLAY"
    http_status = 409

    def __init__(self, message: str = "The pull request layer is out of date and is being rebuilt.", **details):
        super().__init__(message, **details)


class PinMismatch(RetrievalError):
    """The caller pinned a head sha or base generation and the layer being served is a different one."""
    code = "PIN_MISMATCH"
    http_status = 409
