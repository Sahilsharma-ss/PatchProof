/**
 * Turn an ApiError from the retrieval API into something a person can act on. Codes are the stable
 * `code` field of the backend (app/retrieval/errors.py); `kind` lets the UI choose a presentation.
 */
const SOURCE_REASONS = {
  CLONE_MISSING: "The local clone of this repository is not on the server right now.",
  OBJECT_MISSING: "The indexed commit is no longer in the server's clone.",
  SHALLOW_CLONE: "The server's clone is shallow and does not contain the indexed commit.",
  PATH_NOT_IN_COMMIT: "This file is not present at the indexed commit.",
  LINES_OUT_OF_RANGE: "The stored line range does not fit the file Git returned.",
  NO_LINE_RANGE: "This symbol has no recorded line range.",
  READ_FAILED: "Reading from Git failed.",
  INVALID_REFERENCE: "The stored commit or file id is not valid.",
  SNAPSHOT_NOT_READY: "The snapshot is not ready.",
};

export function describeError(err) {
  if (!err) return null;
  const status = err.status;
  const code = err.code;
  if (status === 0) return { kind: "offline", title: "Cannot reach the backend", message: err.message };
  if (status === 401) return { kind: "auth", title: "You are signed out", message: "Sign in again to continue." };
  if (status === 404) {
    return { kind: "not_found", title: "Not found", message: "This item does not exist in the indexed snapshot, or you do not have access to it." };
  }
  if (status === 409 && code === "SNAPSHOT_NOT_READY") {
    return { kind: "not_ready", title: "Snapshot not ready", message: `This repository has no finished index yet (${err.data?.state || "unknown state"}).` };
  }
  if (status === 409 && code === "STALE_OVERLAY") {
    return { kind: "stale", title: "Pull request is being rebuilt",
      message: "The main branch moved since this pull request was analysed. Its analysis is queued again and is shown once it is rebuilt." };
  }
  if (status === 409 && code === "PIN_MISMATCH") {
    return { kind: "moved", title: "The pull request changed", message: "A new commit arrived while this page was open. It reloads for the new head." };
  }
  if (status === 409 && code === "SOURCE_UNAVAILABLE") {
    const reason = err.data?.reason;
    return {
      kind: "source_unavailable", title: "Source is unavailable", reason,
      message: `${SOURCE_REASONS[reason] || "Git could not provide this source."} PatchProof does not show working-tree files instead.`,
    };
  }
  if (status === 413) return { kind: "too_large", title: "File too large", message: err.message };
  if (status === 415) return { kind: "not_text", title: "Not a text file", message: err.message };
  if (status === 422) return { kind: "invalid", title: "Invalid request", message: err.message };
  return { kind: "error", title: "Something went wrong", message: err.message || "Unexpected error." };
}
