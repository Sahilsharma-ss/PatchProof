import { TriangleAlert } from "lucide-react";
import { useMemo } from "react";

import { highlightLines } from "../../utils/highlight";
import { shortSha } from "../../utils/format";
import { Notice } from "../common/feedback";
import { IntegrityBadge } from "./Badges";

/**
 * Source lines exactly as Git holds them at the indexed commit, with line numbers and the facts a reader needs to
 * judge them: which commit, whether the content matches what was indexed, which lines were asked for and which were
 * returned, and every limitation (truncation, lossy decoding, partial parsing). It never shows working-tree files.
 * `slice` is a SourceSlice / SymbolSource from the backend. `highlight` = [firstLine, lastLine] to emphasize.
 */
export function SourceViewer({ slice, highlight }) {
  const lines = useMemo(() => highlightLines(slice.text, slice.language), [slice.text, slice.language]);
  const asked = slice.requested_end_line
    ? `${slice.requested_start_line}–${slice.requested_end_line}`
    : `${slice.requested_start_line}–end`;
  const got = slice.end_line >= slice.start_line ? `${slice.start_line}–${slice.end_line}` : "none";

  return (
    <div className="space-y-3">
      <dl className="flex flex-wrap items-center gap-x-5 gap-y-1.5 text-xs text-muted">
        <div className="flex items-center gap-1.5"><dt>Indexed commit</dt><dd className="font-mono text-fg" title={slice.commit_sha}>{shortSha(slice.commit_sha)}</dd></div>
        <div className="flex items-center gap-1.5"><dt>Content</dt><dd><IntegrityBadge value={slice.integrity} /></dd></div>
        <div className="flex items-center gap-1.5"><dt>Requested lines</dt><dd className="tabular-nums text-fg">{asked}</dd></div>
        <div className="flex items-center gap-1.5"><dt>Returned lines</dt><dd className="tabular-nums text-fg">{got} of {slice.total_lines}</dd></div>
        <div className="flex items-center gap-1.5"><dt>Encoding</dt><dd className="text-fg">{slice.encoding}</dd></div>
      </dl>

      {slice.symbol_start_line && (
        <p className="text-xs text-muted">
          Symbol <span className="font-mono text-fg">{slice.qualified_name}</span> occupies lines {slice.symbol_start_line}–{slice.symbol_end_line}
          {slice.context_before + slice.context_after > 0 && ` (${slice.context_before} lines of context before, ${slice.context_after} after)`}.
        </p>
      )}
      <p className="text-xs text-subtle">
        Line-granular: whole lines are shown, so a symbol&apos;s first or last line can also contain other code.
      </p>

      {slice.truncated && (
        <Notice tone="warning" icon={TriangleAlert} title="Truncated">
          {slice.lines_omitted} requested {slice.lines_omitted === 1 ? "line was" : "lines were"} not returned because of a size limit.
        </Notice>
      )}
      {slice.decoding_lossy && (
        <Notice tone="warning" icon={TriangleAlert} title="Lossy decoding">
          Some bytes are not valid {slice.encoding} and are shown as the replacement character. This is the same text the parser saw.
        </Notice>
      )}
      {slice.integrity === "MISMATCH" && (
        <Notice tone="warning" icon={TriangleAlert} title="Content differs from what was indexed">
          Git returned different bytes for this path than the ones that were parsed (for example an end-of-line conversion),
          so line numbers may not line up with the extracted symbols.
        </Notice>
      )}
      {slice.parse && !slice.parse.complete && (
        <Notice tone="warning" icon={TriangleAlert} title={slice.parse.status === "PARTIAL" ? "Partially parsed file" : "Parsing problem"}>
          {slice.parse.message || "The parser reported a problem."} Symbols and references extracted from this file may be incomplete.
        </Notice>
      )}

      {slice.text === "" ? (
        <p className="rounded-md border border-line p-4 text-sm text-muted">This file is empty.</p>
      ) : (
        <div className="overflow-x-auto rounded-md border border-line bg-surface-2" role="region" aria-label={`Source of ${slice.path}`}>
          <table className="w-full border-collapse font-mono text-[12.5px] leading-5">
            <tbody>
              {lines.map((segments, i) => {
                const n = slice.start_line + i;
                const marked = highlight && n >= highlight[0] && n <= highlight[1];
                return (
                  <tr key={n} id={`L${n}`} className={`src-line ${marked ? "is-symbol" : ""}`}>
                    <td className="select-none border-r border-line px-3 text-right align-top text-subtle tabular-nums" data-line={n}>{n}</td>
                    <td className="whitespace-pre px-3">
                      {segments.map((seg, j) => <span key={j} className={seg.cls}>{seg.text}</span>)}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
