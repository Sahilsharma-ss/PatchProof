"""Read-only retrieval layer over the Repository Knowledge Base (design: docs/06_Retrieval_Layer_Design.md)."""
from .access import RepoAccess, authorize_repository, system_access
from .errors import (InvalidArgument, NotFound, RetrievalError, SnapshotNotReady, SourceTooLarge,
                     SourceUnavailable)
from .scope import SnapshotScope, resolve_pr_scope, resolve_scope
from .service import RetrievalService
from .transactions import begin_read_transaction, read_transaction

__all__ = [
    "RepoAccess", "authorize_repository", "system_access", "SnapshotScope", "resolve_scope", "resolve_pr_scope",
    "RetrievalService", "begin_read_transaction", "read_transaction", "RetrievalError", "NotFound",
    "InvalidArgument", "SnapshotNotReady", "SourceUnavailable", "SourceTooLarge",
]
