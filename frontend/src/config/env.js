// Everything configurable at build time lives here. Nothing in this file is secret:
// Vite exposes only VITE_* variables to the browser, and none should ever hold a key.

export const API_URL = (import.meta.env.VITE_API_URL || "http://localhost:8000").replace(/\/$/, "");

// Demo mode: simulated API responses from src/mocks. Off unless explicitly enabled.
export const USE_MOCK_API = import.meta.env.VITE_API_MOCK === "true";

// Optional link to the GitHub App's installation/permissions page.
export const GITHUB_APP_URL = import.meta.env.VITE_GITHUB_APP_URL || "";

// Optional link to the project's source repository (footer).
export const PROJECT_GITHUB_URL = import.meta.env.VITE_PROJECT_GITHUB_URL || "";
