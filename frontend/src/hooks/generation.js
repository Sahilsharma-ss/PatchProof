/** Identifies the indexed snapshot: a different commit, or the same commit re-published, is a new generation. */
export function generationOf(status) {
  return `${status?.commit_sha || "none"}@${status?.ready_at || "none"}`;
}
