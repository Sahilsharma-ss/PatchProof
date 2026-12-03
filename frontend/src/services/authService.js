import { API_URL, USE_MOCK_API } from "../config/env";
import { request } from "./api";

/** The logged-in user, or null when there is no session. Other errors propagate. */
export async function getCurrentUser(signal) {
  try {
    const data = await request("/api/auth/me", { signal, silent401: true });
    return data.user;
  } catch (err) {
    if (err.status === 401) return null;
    throw err;
  }
}

/**
 * Starts the existing GitHub login. The backend redirects to GitHub, then back
 * to the frontend at /dashboard with the session cookie set.
 */
export function loginWithGitHub() {
  if (USE_MOCK_API) {
    sessionStorage.setItem("patchproof.mock.session", "1");
    window.location.assign("/dashboard");
    return;
  }
  window.location.assign(`${API_URL}/api/auth/github/login`);
}

export async function logout() {
  if (USE_MOCK_API) sessionStorage.removeItem("patchproof.mock.session");
  try {
    await request("/api/auth/logout", { method: "POST", silent401: true });
  } catch {
    /* the local state is cleared either way */
  }
}

// Not implemented in the backend yet. The UI shows these as unavailable instead of pretending.
export const AUTH_METHODS = {
  github: { available: true },
  google: { available: false },
  emailPassword: { available: false },
  passwordReset: { available: false },
};
