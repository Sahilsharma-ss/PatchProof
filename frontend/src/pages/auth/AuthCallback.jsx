import { useEffect } from "react";
import { Navigate, useNavigate, useSearchParams } from "react-router-dom";

import { LinkButton } from "../../components/common/Button";
import { ErrorState, Skeleton } from "../../components/common/feedback";
import { useAuth } from "../../context/AuthContext";

/**
 * Landing spot after an external sign-in. The GitHub flow currently ends at /dashboard
 * (the backend redirects there), so this page mainly exists for the planned providers:
 * it re-checks the session and then moves on.
 */
export default function AuthCallback() {
  const [params] = useSearchParams();
  const providerError = params.get("error");
  const { status, refresh } = useAuth();
  const navigate = useNavigate();

  useEffect(() => {
    if (providerError) return;
    refresh();
  }, [providerError, refresh]);

  useEffect(() => {
    if (status === "authenticated") navigate("/dashboard", { replace: true });
  }, [status, navigate]);

  if (providerError) {
    return (
      <div className="mx-auto max-w-md px-6 py-24">
        <ErrorState title="Sign-in was not completed" message={params.get("error_description") || providerError} />
        <div className="mt-4"><LinkButton to="/login" variant="secondary">Back to login</LinkButton></div>
      </div>
    );
  }
  if (status === "anonymous") return <Navigate to="/login" replace />;

  return (
    <div className="mx-auto max-w-md space-y-3 px-6 py-24" aria-busy="true" role="status">
      <Skeleton className="h-5 w-40" />
      <Skeleton className="h-4 w-64" />
      <span className="sr-only">Completing sign-in</span>
    </div>
  );
}
