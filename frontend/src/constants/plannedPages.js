// Pages whose backend does not exist yet. Each entry lists the API the page needs; the full
// request/response shapes are in frontend/docs/API_CONTRACTS.md. Nothing here is mock data.

export const PLANNED = {
  activity: {
    title: "Activity",
    summary: "A chronological feed of repository, scan and review events across all projects.",
    needs: [["GET", "/api/activity", "Events for the current user: type, project, timestamp, link target"]],
  },
  pullRequests: {
    title: "Pull Requests",
    summary: "Pull requests for this repository with their GitHub state and PatchProof review state.",
    needs: [
      ["GET", "/api/projects/{id}/pull-requests", "Paginated list with filters (state, review status, author)"],
      ["POST", "/webhooks/github", "Receive pull_request events to detect new and updated PRs"],
    ],
  },
  pullRequest: {
    title: "Pull request",
    summary: "One pull request: changed files, diff, impact analysis, review reports, verification results.",
    needs: [
      ["GET", "/api/projects/{id}/pull-requests/{number}", "Header, commits, overlay status, review history"],
      ["GET", "/api/projects/{id}/pull-requests/{number}/files", "Changed files with unified diffs"],
      ["GET", "/api/projects/{id}/pull-requests/{number}/impact", "Changed symbols, callers, callees, broken references"],
      ["POST", "/api/projects/{id}/pull-requests/{number}/reviews", "Start a review run"],
    ],
  },
  scan: {
    title: "Scan",
    summary: "Details of one scan: counts, language distribution, parse errors and skipped files.",
    needs: [["GET", "/api/projects/{id}/scans/{scanId}", "Scan metadata, per-file results, errors"]],
  },
  reviews: {
    title: "Review Runs",
    summary: "Every AI review execution for this project, with status, findings and verification counts.",
    needs: [["GET", "/api/projects/{id}/reviews", "Paginated review runs with trigger, status, counts"]],
  },
  review: {
    title: "Review report",
    summary: "Pipeline stages, agent results, findings with evidence, generated tests and baseline-versus-PR results.",
    needs: [
      ["GET", "/api/projects/{id}/reviews/{reviewId}", "Header, pipeline stages, agent results, summary counts"],
      ["GET", "/api/projects/{id}/reviews/{reviewId}/findings", "Findings with code, tests, evidence, remediation"],
      ["PATCH", "/api/findings/{findingId}/feedback", "Developer feedback, kept separate from verification status"],
    ],
  },
  findings: {
    title: "Findings",
    summary: "All findings across review runs, filterable by severity, verification status and category.",
    needs: [["GET", "/api/projects/{id}/findings", "Paginated findings with filters"]],
  },
  knowledgeBase: {
    title: "Knowledge Base",
    summary: "Explore files, symbols, parameters, imports and calls stored for this repository.",
    needs: [
      ["GET", "/api/projects/{id}/files", "File tree with language and parse status"],
      ["GET", "/api/projects/{id}/files/content?path=&commit=", "Source read from Git at the indexed commit"],
      ["GET", "/api/projects/{id}/symbols?q=&type=&file=", "Symbol search and outline"],
      ["GET", "/api/projects/{id}/symbols/{symbolId}", "Parameters, imports, callers, callees, resolution status"],
    ],
  },
  dependencies: {
    title: "Dependency Graph",
    summary: "Bounded neighborhoods of the file, call and inheritance graphs. Needs reference resolution to be meaningful.",
    needs: [
      ["GET", "/api/projects/{id}/graph?mode=&node=&depth=", "Nodes and edges around one node, with confidence"],
      ["GET", "/api/projects/{id}/pull-requests/{number}/impact-graph", "Added, modified, deleted and indirectly affected nodes"],
    ],
  },
};
