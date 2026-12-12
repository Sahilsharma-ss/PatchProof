// Pages whose backend does not exist yet. Each entry lists the API the page needs; the full
// request/response shapes are in frontend/docs/API_CONTRACTS.md. Nothing here is mock data.

export const PLANNED = {
  activity: {
    title: "Activity",
    summary: "A chronological feed of repository, scan and review events across all projects.",
    needs: [["GET", "/api/activity", "Events for the current user: type, project, timestamp, link target"]],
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
};
