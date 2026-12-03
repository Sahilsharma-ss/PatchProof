import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";

import { UNAUTHORIZED_EVENT } from "../services/api";
import { queryClient } from "../query/client";
import { getCurrentUser, logout as logoutRequest } from "../services/authService";

/**
 * Central authentication state.
 *   status: "loading" | "authenticated" | "anonymous" | "error"
 * "error" means the backend could not be asked (so we do not claim the user is logged out).
 */
const AuthContext = createContext(null);

export function AuthProvider({ children }) {
  const [state, setState] = useState({ status: "loading", user: null, error: null });

  const refresh = useCallback(async (signal) => {
    try {
      const user = await getCurrentUser(signal);
      setState(user
        ? { status: "authenticated", user, error: null }
        : { status: "anonymous", user: null, error: null });
    } catch (err) {
      if (err.name === "AbortError") return;
      setState({ status: "error", user: null, error: err.message });
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    // eslint-disable-next-line react-hooks/set-state-in-effect
    refresh(controller.signal);
    return () => controller.abort();
  }, [refresh]);

  // Any API call that comes back 401 means the session ended.
  useEffect(() => {
    const onUnauthorized = () => {
      queryClient.clear();
      setState({ status: "anonymous", user: null, error: null });
    };
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
  }, []);

  const logout = useCallback(async () => {
    await logoutRequest();
    queryClient.clear();                       // nothing from this user may be shown to the next one
    setState({ status: "anonymous", user: null, error: null });
  }, []);

  const value = useMemo(() => ({ ...state, refresh, logout }), [state, refresh, logout]);
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

// eslint-disable-next-line react-refresh/only-export-components
export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside AuthProvider");
  return ctx;
}
