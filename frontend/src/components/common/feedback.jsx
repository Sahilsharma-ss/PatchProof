import { AlertCircle, RefreshCw } from "lucide-react";

import { Button } from "./Button";

export function Skeleton({ className = "" }) {
  return <div className={`skeleton rounded-md ${className}`} aria-hidden="true" />;
}

export function EmptyState({ icon: Icon, title, children, action }) {
  return (
    <div className="flex flex-col items-center justify-center rounded-lg border border-dashed border-line-strong px-6 py-14 text-center">
      {Icon && (
        <div className="mb-4 flex h-11 w-11 items-center justify-center rounded-lg bg-surface-2 text-muted">
          <Icon size={22} aria-hidden="true" />
        </div>
      )}
      <h3 className="text-base font-medium">{title}</h3>
      {children && <p className="mt-1.5 max-w-md text-sm text-muted">{children}</p>}
      {action && <div className="mt-5">{action}</div>}
    </div>
  );
}

export function ErrorState({ title = "Something went wrong", message, onRetry }) {
  return (
    <div role="alert" className="rounded-lg border border-danger/30 bg-danger-soft p-5">
      <div className="flex items-start gap-3">
        <AlertCircle size={18} className="mt-0.5 shrink-0 text-danger" aria-hidden="true" />
        <div className="min-w-0 flex-1">
          <h3 className="font-medium text-danger">{title}</h3>
          {message && <p className="mt-1 break-words text-sm text-fg/80">{message}</p>}
          {onRetry && (
            <Button size="sm" className="mt-3" onClick={onRetry}>
              <RefreshCw size={14} aria-hidden="true" /> Try again
            </Button>
          )}
        </div>
      </div>
    </div>
  );
}

export function Notice({ tone = "info", icon: Icon, title, children }) {
  const tones = {
    info: "border-info/30 bg-info-soft",
    warning: "border-warning/30 bg-warning-soft",
    neutral: "border-line bg-surface-2",
  };
  const text = { info: "text-info", warning: "text-warning", neutral: "text-muted" };
  return (
    <div className={`flex gap-3 rounded-lg border p-4 text-sm ${tones[tone]}`}>
      {Icon && <Icon size={17} className={`mt-0.5 shrink-0 ${text[tone]}`} aria-hidden="true" />}
      <div className="min-w-0">
        {title && <div className={`font-medium ${text[tone]}`}>{title}</div>}
        {children && <div className="text-fg/80">{children}</div>}
      </div>
    </div>
  );
}
