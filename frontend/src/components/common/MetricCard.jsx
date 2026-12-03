import { Skeleton } from "./feedback";

/**
 * `value` undefined/null means the backend does not provide this metric yet:
 * the card says so instead of showing a made-up zero.
 */
export function MetricCard({ label, value, hint, icon: Icon, loading = false }) {
  const unavailable = value === undefined || value === null;
  return (
    <div className="rounded-lg border border-line bg-surface p-4">
      <div className="flex items-center justify-between text-muted">
        <span className="text-[13px]">{label}</span>
        {Icon && <Icon size={16} aria-hidden="true" />}
      </div>
      <div className="mt-2">
        {loading ? (
          <Skeleton className="h-7 w-16" />
        ) : unavailable ? (
          <span className="text-sm text-subtle" title="The backend does not provide this yet">
            Not available yet
          </span>
        ) : (
          <span className="text-2xl font-semibold tabular-nums">{value}</span>
        )}
      </div>
      {hint && <p className="mt-1 text-xs text-subtle">{hint}</p>}
    </div>
  );
}
