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
