import { ErrorState, EmptyState, Skeleton } from "../common/feedback";
import { describeError } from "../../query/errors";

/**
 * Loading / error / empty / data presentation for a react-query result.
 *   <QueryState query={q} isEmpty={(env) => env.data.length === 0} empty={{ title: "..." }}>{(env) => ...}</QueryState>
 */
export function QueryState({ query, isEmpty, empty, rows = 3, children }) {
  if (query.isPending) {
    return (
      <div className="space-y-2" aria-busy="true" aria-label="Loading">
        {Array.from({ length: rows }, (_, i) => <Skeleton key={i} className="h-8" />)}
      </div>
    );
  }
  if (query.isError) {
    const d = describeError(query.error);
    return <ErrorState title={d.title} message={d.message} onRetry={d.kind === "auth" ? undefined : () => query.refetch()} />;
  }
  if (isEmpty?.(query.data)) {
    return <EmptyState icon={empty?.icon} title={empty?.title || "Nothing here"}>{empty?.children}</EmptyState>;
  }
  return children(query.data);
}
