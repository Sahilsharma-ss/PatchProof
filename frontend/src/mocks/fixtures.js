// DEMO DATA ONLY. Used when VITE_API_MOCK=true; never mixed with real API responses.

export const MOCK_USER = {
  id: 1001,
  login: "demo-user",
  name: "Demo User",
  avatar_url: null,
};

export const MOCK_REPOSITORIES = [
  {
    id: 9001, name: "billing-service", full_name: "demo-org/billing-service", private: true,
    description: "Invoices, discounts and tax calculation.", language: "Python",
    default_branch: "main", html_url: "https://github.com/demo-org/billing-service", installation_id: 1,
  },
  {
    id: 9002, name: "web-dashboard", full_name: "demo-org/web-dashboard", private: false,
    description: "React dashboard for the billing platform.", language: "JavaScript",
    default_branch: "main", html_url: "https://github.com/demo-org/web-dashboard", installation_id: 1,
  },
  {
    id: 9003, name: "inventory-api", full_name: "demo-org/inventory-api", private: true,
    description: null, language: "Java",
    default_branch: "develop", html_url: "https://github.com/demo-org/inventory-api", installation_id: 1,
  },
  {
    id: 9004, name: "data-pipeline", full_name: "demo-org/data-pipeline", private: false,
    description: "Nightly ETL jobs.", language: "Python",
    default_branch: "main", html_url: "https://github.com/demo-org/data-pipeline", installation_id: 1,
  },
  {
    id: 9005, name: "unreachable-repo", full_name: "demo-user/unreachable-repo", private: true,
    description: "Demo: cloning this one fails, to show the error state.", language: "TypeScript",
    default_branch: "main", html_url: "https://github.com/demo-user/unreachable-repo", installation_id: 2,
  },
];

const ago = (minutes) => new Date(Date.now() - minutes * 60_000).toISOString();

// Repositories that are already connected when the demo starts.
export const MOCK_CONNECTED = {
  9001: {
    state: "READY",
    commit_sha: "8e4df32ed0b3e2ad06c670283ff2f57b78733df4",
    ready_at: ago(42), last_fetched_at: ago(43),
    counts: { files: 148, symbols: 1203 },
    last_scan: {
      status: "COMPLETED", type: "FULL", started_at: ago(44), completed_at: ago(42),
      files_added: 148, files_updated: 0, files_unchanged: 0, files_deleted: 0, files_failed: 0, error: null,
    },
  },
  9002: {
    state: "READY",
    commit_sha: "182e792e0c12c932bf4b1c3c5daa58592d0224c6",
    ready_at: ago(600), last_fetched_at: ago(601),
    counts: { files: 30, symbols: 46 },
    last_scan: {
      status: "COMPLETED_WITH_ERRORS", type: "INCREMENTAL", started_at: ago(601), completed_at: ago(600),
      files_added: 0, files_updated: 2, files_unchanged: 27, files_deleted: 0, files_failed: 1,
      error: "1 file(s) failed. src/components/InfoForm.jsx: SyntaxError: unexpected syntax near line 383",
    },
  },
};
