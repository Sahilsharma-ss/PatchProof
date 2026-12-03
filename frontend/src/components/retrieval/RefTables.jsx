import { Link } from "react-router-dom";

import { ReferenceBadge } from "./Badges";

const th = "px-3 py-2 text-left text-xs font-medium text-muted";
const td = "px-3 py-2 align-top";

export function RawNotice() {
  return (
    <p className="text-xs text-subtle">
      These are references as the parser extracted them. A name that matches a symbol is not a verified relationship;
      only entries badged <span className="font-medium">Resolved</span> carry a result stored by a resolver, and none does yet.
    </p>
  );
}

/** Raw calls: text as extracted, never "calls X". `fileLink(path, line)` optionally links the line to the source. */
export function RawCallsTable({ calls, showFile = false, fileLink }) {
  return (
    <div className="overflow-x-auto rounded-md border border-line">
      <table className="w-full text-sm">
        <thead className="bg-surface-2"><tr>
          {showFile && <th className={th}>File</th>}
          <th className={th}>Line</th><th className={th}>Call (as written)</th><th className={th}>Made in</th>
          <th className={th}>Kind</th><th className={th}>Reference</th>
        </tr></thead>
        <tbody className="divide-y divide-line">
          {calls.map((c) => (
            <tr key={c.call_id}>
              {showFile && <td className={`${td} font-mono text-xs break-all`}>{fileLink ? <Link className="text-brand hover:underline" to={fileLink(c.file_path, c.line)}>{c.file_path}</Link> : c.file_path}</td>}
              <td className={`${td} tabular-nums`}>{c.line ?? "—"}</td>
              <td className={`${td} font-mono text-[13px]`}>
                {c.callee_expr || c.called_name}
                {c.arguments?.length > 0 && <span className="text-subtle" title={c.arguments.join(", ")}>({c.arg_count ?? c.arguments.length} args)</span>}
                {Object.entries(c.flags || {}).filter(([, v]) => v).map(([k]) => <span key={k} className="ml-1.5 rounded bg-neutral-soft px-1.5 py-0.5 text-[11px] text-neutral">{k.replace(/^is_/, "").replace(/_/g, " ")}</span>)}
              </td>
              <td className={`${td} font-mono text-xs`}>{c.source_symbol || <span className="text-subtle">module level</span>}</td>
              <td className={`${td} text-xs`}>{c.call_kind || "—"}</td>
              <td className={td}><ReferenceBadge item={c} /></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function RawImportsTable({ imports }) {
  return (
    <div className="overflow-x-auto rounded-md border border-line">
      <table className="w-full text-sm">
        <thead className="bg-surface-2"><tr>
          <th className={th}>Line</th><th className={th}>Module</th><th className={th}>Imported</th>
          <th className={th}>Notes</th><th className={th}>Reference</th>
        </tr></thead>
        <tbody className="divide-y divide-line">
          {imports.map((i) => (
            <tr key={i.import_id}>
              <td className={`${td} tabular-nums`}>{i.line ?? "—"}</td>
              <td className={`${td} font-mono text-[13px] break-all`}>{i.is_relative ? ".".repeat(i.relative_level || 1) : ""}{i.module}</td>
              <td className={`${td} font-mono text-[13px]`}>
                {i.is_star ? "*" : i.imported_name || "—"}{i.alias && <span className="text-subtle"> as {i.alias}</span>}
              </td>
              <td className={`${td} text-xs text-muted`}>
                {[i.is_static && "static", i.is_conditional && "conditional", i.is_type_checking && "type-checking only", i.scope && i.scope !== "module" && i.scope].filter(Boolean).join(", ") || "—"}
              </td>
              <td className={td}><ReferenceBadge item={i} /></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
