/** Titled panel. `icon` is a lucide component, `action` a node shown at the right of the title. */
export function Card({ id, title, icon: Icon, action, children, className = "" }) {
  return (
    <section aria-labelledby={id} className={`rounded-lg border border-line bg-surface p-5 ${className}`}>
      <div className="flex items-center justify-between gap-3">
        <h2 id={id} className="flex items-center gap-2 font-medium">
          {Icon && <Icon size={16} aria-hidden="true" />} {title}
        </h2>
        {action}
      </div>
      <div className="mt-3">{children}</div>
    </section>
  );
}

/** Wrap <Row>s so they get dividers and correct <dl> semantics. */
export function Rows({ children }) {
  return <dl className="divide-y divide-line">{children}</dl>;
}

export function Row({ label, children }) {
  return (
    <div className="flex items-start justify-between gap-4 py-2.5 text-sm">
      <dt className="text-muted">{label}</dt>
      <dd className="min-w-0 break-words text-right">{children}</dd>
    </div>
  );
}

export function Unavailable({ why = "Not available yet" }) {
  return <span className="text-subtle">{why}</span>;
}
