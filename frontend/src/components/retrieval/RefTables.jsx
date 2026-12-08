import { Fragment, useState } from "react";
import { Link } from "react-router-dom";

import { ReferenceBadge } from "./Badges";
import { EvidencePanel, EvidenceToggle } from "./Resolution";

const th = "px-3 py-2 text-left text-xs font-medium text-muted";
const td = "px-3 py-2 align-top";

export function RawNotice() {
  return (
    <p className="text-xs text-subtle">
      These are references as the parser extracted them, each with the result a resolver stored for it. A name that matches a symbol
      is not a verified relationship: only <span className="font-medium">Resolved</span> entries carry proof. <span className="font-medium">Ambiguous</span>,{" "}
      <span className="font-medium">External</span>, <span className="font-medium">Unresolved</span> and <span className="font-medium">Pending</span> references
      are not links. Open &quot;Evidence&quot; on a row to see why.
    </p>
  );
}

/** Raw calls: text as extracted, never "calls X". `fileLink(path, line)` optionally links the line to the source. */
export function RawCallsTable({ calls, showFile = false, fileLink, base }) {
  const [open, setOpen] = useState(null);
  const cols = 6 + (showFile ? 1 : 0) + (base ? 1 : 0);
  return (
    <div className="overflow-x-auto rounded-md border border-line">
      <table className="w-full text-sm">
        <thead className="bg-surface-2"><tr>
          {showFile && <th className={th}>File</th>}
          <th className={th}>Line</th><th className={th}>Call (as written)</th><th className={th}>Made in</th>
          <th className={th}>Kind</th><th className={th}>Reference</th>{base && <th className={th} />}
        </tr></thead>
        <tbody className="divide-y divide-line">
          {calls.map((c) => (
            <Fragment key={c.call_id}>
            <tr>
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
              {base && <td className={td}><EvidenceToggle open={open === c.call_id} onToggle={() => setOpen(open === c.call_id ? null : c.call_id)} label={`${c.callee_expr || c.called_name} at line ${c.line}`} /></td>}
            </tr>
            {base && open === c.call_id && <tr><td colSpan={cols} className="bg-surface-2 px-3 py-2"><EvidencePanel kind="call" referenceId={c.call_id} base={base} /></td></tr>}
            </Fragment>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function RawImportsTable({ imports, base }) {
  const [open, setOpen] = useState(null);
  return (
    <div className="overflow-x-auto rounded-md border border-line">
      <table className="w-full text-sm">
        <thead className="bg-surface-2"><tr>
          <th className={th}>Line</th><th className={th}>Module</th><th className={th}>Imported</th>
          <th className={th}>Notes</th><th className={th}>Reference</th>{base && <th className={th} />}
        </tr></thead>
        <tbody className="divide-y divide-line">
          {imports.map((i) => (
            <Fragment key={i.import_id}>
            <tr>
              <td className={`${td} tabular-nums`}>{i.line ?? "—"}</td>
              <td className={`${td} font-mono text-[13px] break-all`}>{i.is_relative ? ".".repeat(i.relative_level || 1) : ""}{i.module}</td>
              <td className={`${td} font-mono text-[13px]`}>
                {i.is_star ? "*" : i.imported_name || "—"}{i.alias && <span className="text-subtle"> as {i.alias}</span>}
              </td>
              <td className={`${td} text-xs text-muted`}>
                {[i.is_static && "static", i.is_conditional && "conditional", i.is_type_checking && "type-checking only", i.scope && i.scope !== "module" && i.scope].filter(Boolean).join(", ") || "—"}
              </td>
              <td className={td}><ReferenceBadge item={i} /></td>
              {base && <td className={td}><EvidenceToggle open={open === i.import_id} onToggle={() => setOpen(open === i.import_id ? null : i.import_id)} label={`${i.module} at line ${i.line}`} /></td>}
            </tr>
            {base && open === i.import_id && <tr><td colSpan={6} className="bg-surface-2 px-3 py-2"><EvidencePanel kind="import" referenceId={i.import_id} base={base} /></td></tr>}
            </Fragment>
          ))}
        </tbody>
      </table>
    </div>
  );
}
