/** Real events derivable from a repository status: when it was fetched, indexed or failed. */
export function eventsFromProject(project) {
  const { status, repo, id } = project;
  if (!status) return [];
  const to = `/projects/${id}`;
  const out = [];
  if (status.last_scan?.completed_at && status.state === "READY") {
    out.push({
      id: `${id}-ready`, tone: "success", at: status.ready_at || status.last_scan.completed_at, to,
      title: `${repo.full_name} indexed`,
      detail: status.counts ? `${status.counts.files} files, ${status.counts.symbols} symbols` : undefined,
    });
  }
  if (status.state === "FAILED" && status.last_scan) {
    out.push({
      id: `${id}-failed`, tone: "danger", at: status.last_scan.completed_at || status.last_scan.started_at, to,
      title: `Scan failed for ${repo.full_name}`, detail: status.last_scan.error || undefined,
    });
  }
  if (status.last_fetched_at) {
    out.push({ id: `${id}-fetched`, tone: "info", at: status.last_fetched_at, to, title: `${repo.full_name} cloned or updated` });
  }
  return out.filter((e) => e.at);
}
