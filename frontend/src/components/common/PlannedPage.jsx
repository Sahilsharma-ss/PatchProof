import { Info } from "lucide-react";

import { StatusBadge } from "./StatusBadge";

const METHOD_CLASSES = {
  GET: "bg-info-soft text-info", POST: "bg-success-soft text-success",
  PATCH: "bg-warning-soft text-warning", DELETE: "bg-danger-soft text-danger",
};

/**
 * Honest placeholder for a feature the backend does not provide yet: says so, and lists the
 * API the page will need. Shows no fake data.
 */
export function PlannedPage({ config }) {
  return (
    <div className="space-y-6">
      <header>
        <div className="flex items-center gap-3">
          <h1 className="text-2xl font-semibold tracking-tight">{config.title}</h1>
          <StatusBadge tone="neutral">Planned</StatusBadge>
        </div>
        <p className="mt-1 max-w-2xl text-sm text-muted">{config.summary}</p>
      </header>

      <div className="flex gap-3 rounded-lg border border-line bg-surface-2 p-4 text-sm">
        <Info size={17} className="mt-0.5 shrink-0 text-muted" aria-hidden="true" />
        <p className="text-muted">
          This page is not available yet because the backend does not provide this data. Nothing is simulated here.
        </p>
      </div>

      <section aria-labelledby="needs">
        <h2 id="needs" className="mb-2 text-sm font-medium">Backend API required</h2>
        <div className="overflow-x-auto rounded-lg border border-line bg-surface">
          <table className="w-full text-left text-sm">
            <tbody className="divide-y divide-line">
              {config.needs.map(([method, path, purpose]) => (
                <tr key={`${method}${path}`}>
                  <td className="w-24 px-4 py-3">
                    <span className={`rounded px-2 py-0.5 font-mono text-xs font-medium ${METHOD_CLASSES[method] || METHOD_CLASSES.GET}`}>
                      {method}
                    </span>
                  </td>
                  <td className="px-4 py-3 font-mono text-[13px]">{path}</td>
                  <td className="px-4 py-3 text-muted">{purpose}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="mt-2 text-xs text-subtle">Proposed shapes are in frontend/docs/API_CONTRACTS.md. These are proposals, not existing endpoints.</p>
      </section>
    </div>
  );
}

/**
 * A section of an otherwise real page whose data does not exist yet.
 * `needs` is a short list of "METHOD /path" strings.
 */
export function PlannedSection({ title, children, needs = [] }) {
  return (
    <section className="rounded-lg border border-dashed border-line-strong p-5">
      <div className="flex items-center gap-3">
        <h2 className="font-medium">{title}</h2>
        <StatusBadge tone="neutral">Planned</StatusBadge>
      </div>
      <p className="mt-1.5 text-sm text-muted">{children}</p>
      {needs.length > 0 && (
        <ul className="mt-3 space-y-1">
          {needs.map((n) => <li key={n} className="font-mono text-xs text-subtle">{n}</li>)}
        </ul>
      )}
    </section>
  );
}
