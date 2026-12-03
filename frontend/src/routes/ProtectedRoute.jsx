import { Navigate, Outlet, useLocation } from "react-router-dom";
import { ShieldCheck } from "lucide-react";

import { ErrorState, Skeleton } from "../components/common/feedback";
import { useAuth } from "../context/AuthContext";

/** Renders the nested routes only for a logged-in user. */
export function ProtectedRoute() {
  const { status, error, refresh } = useAuth();
  const location = useLocation();

  if (status === "loading") {
    return (
      <div className="mx-auto max-w-md space-y-3 px-6 py-24" aria-busy="true" aria-label="Checking your session">
        <ShieldCheck className="text-subtle" size={22} aria-hidden="true" />
        <Skeleton className="h-5 w-48" />
        <Skeleton className="h-4 w-72" />
      </div>
    );
  }

  if (status === "error") {
    return (
      <div className="mx-auto max-w-lg px-6 py-24">
        <ErrorState title="Could not verify your session" message={error} onRetry={() => refresh()} />
        <p className="mt-3 text-sm text-muted">
          Your login is not affected; the backend just could not be reached.
        </p>
      </div>
    );
  }

  if (status === "anonymous") {
    return <Navigate to="/login" replace state={{ from: location.pathname + location.search }} />;
  }

  return <Outlet />;
}
