import { ChevronDown, ChevronRight } from "lucide-react";
import { Fragment, useState } from "react";

import { usePrRelationships, usePrSymbol, usePrSymbolSource } from "../../hooks/pullRequests";
import { useSymbolSource } from "../../hooks/retrieval";
import { shortSha } from "../../utils/format";
import { Row, Rows } from "../common/Card";
import { Notice } from "../common/feedback";
import { StatusBadge } from "../common/StatusBadge";
import { ParseBadge, StatusPill } from "../retrieval/Badges";
import { QueryState } from "../retrieval/QueryState";
import { SourceViewer } from "../retrieval/SourceViewer";

const th = "px-3 py-2 text-left text-xs font-medium text-muted";
const td = "px-3 py-2 align-top";

// ------------------------------------------------------------------------------------------------ vocabularies

/** Layer states of the backend (OverlayStatus.state) in words a reader can act on. */
const LAYER_STATE = {
  CURRENT: ["success", "Analysed"],
  STALE: ["warning", "Re-analysing (main branch moved)"],
  BUILDING: ["info", "Analysing"],
  NOT_BUILT: ["info", "Queued"],
  FAILED: ["danger", "Analysis failed"],
};

export function LayerBadge({ state }) {
  const [tone, label] = LAYER_STATE[state] || ["neutral", state || "Unknown"];
  return <StatusBadge tone={tone} spinning={state === "BUILDING"}>{label}</StatusBadge>;
}

const FILE_CHANGE = { ADDED: ["success", "Added"], MODIFIED: ["info", "Modified"], DELETED: ["danger", "Deleted"], RENAMED: ["neutral", "Renamed"] };

const SYMBOL_CHANGE = {
  ADDED: ["success", "Added", "A declaration that does not exist on the main branch."],
  REMOVED: ["danger", "Removed", "A declaration of the main branch that this pull request deletes."],
  CONTRACT_CHANGED: ["warning", "Signature changed", "Its contract changed (parameters, return type, decorators, ...): callers may break."],
  BODY_CHANGED: ["info", "Body changed", "Same contract, different body: behaviour may differ for callers."],
};

export function SymbolChangeBadge({ change }) {
  const [tone, label, meaning] = SYMBOL_CHANGE[change] || ["neutral", change?.startsWith("FILE_") ? "File-level change" : change, ""];
  return <span title={meaning}><StatusBadge tone={tone}>{label}</StatusBadge></span>;
}

const ref = (r) => (r ? `${r.qualified_name}` : "—");
const where = (r) => (r ? `${r.file_path}:${r.start_line}` : "");

// ------------------------------------------------------------------------------------------------ changed files

export function ChangedFilesTable({ files }) {
  return (
    <div className="overflow-x-auto rounded-md border border-line">
      <table className="w-full text-sm">
        <thead className="bg-surface-2"><tr>
          <th className={th}>Change</th><th className={th}>File</th><th className={th}>Language</th><th className={th}>Lines</th><th className={th}>Parsing</th>
        </tr></thead>
        <tbody className="divide-y divide-line">
          {files.map((f) => {
            const [tone, label] = FILE_CHANGE[f.change] || ["neutral", f.change];
            return (
              <tr key={f.path}>
                <td className={td}><StatusBadge tone={tone}>{label}</StatusBadge></td>
                <td className={`${td} font-mono text-xs`}>
                  {f.path}{f.old_path && <span className="text-subtle"> (from {f.old_path})</span>}
                  {f.is_test && <span className="ml-2"><StatusBadge tone="neutral">test</StatusBadge></span>}
                </td>
                <td className={td}>{f.language || "—"}</td>
                <td className={`${td} tabular-nums`}>{f.line_count ?? "—"}</td>
                <td className={td}><ParseBadge status={f.parse?.status} /></td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ changed symbols

const LIVE = ["ADDED", "CONTRACT_CHANGED", "BODY_CHANGED"];
const HAS_BEFORE = ["CONTRACT_CHANGED", "BODY_CHANGED", "REMOVED"];

export function ChangedSymbolsTable({ n, head, baseSha, symbols }) {
  const [open, setOpen] = useState(null);
  return (
    <div className="overflow-x-auto rounded-md border border-line">
      <table className="w-full text-sm">
        <thead className="bg-surface-2"><tr>
          <th className={th} aria-label="Open" /><th className={th}>Change</th><th className={th}>Declaration</th><th className={th}>Type</th><th className={th}>Location</th>
        </tr></thead>
        <tbody className="divide-y divide-line">
          {symbols.map((s, i) => {
            const key = `${s.path}:${s.qualified_name}:${s.start_line}:${i}`;
            const isOpen = open === key;
            return (
              <Fragment key={key}>
                <tr>
                  <td className={td}>
                    <button type="button" onClick={() => setOpen(isOpen ? null : key)} aria-expanded={isOpen}
                      aria-label={`${isOpen ? "Hide" : "Show"} details of ${s.qualified_name || s.path}`} className="text-muted hover:text-fg">
                      {isOpen ? <ChevronDown size={16} aria-hidden="true" /> : <ChevronRight size={16} aria-hidden="true" />}
                    </button>
                  </td>
                  <td className={td}><SymbolChangeBadge change={s.change} /></td>
                  <td className={`${td} font-mono text-xs`}>{s.qualified_name || <span className="text-subtle">(file-level)</span>}</td>
                  <td className={td}>{s.symbol_type ? s.symbol_type.toLowerCase() : "—"}</td>
                  <td className={`${td} font-mono text-xs`}>{s.path}{s.start_line ? `:${s.start_line}` : ""}</td>
                </tr>
                {isOpen && (
                  <tr><td colSpan={5} className="bg-surface-2/40 px-4 py-4">
                    <SymbolPanel n={n} head={head} baseSha={baseSha} s={s} />
                  </td></tr>
                )}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** Everything the system holds about one changed declaration: detail, relationships, and the code before and after. */
function SymbolPanel({ n, head, baseSha, s }) {
  const live = LIVE.includes(s.change) && !!s.symbol_id;
  const before = HAS_BEFORE.includes(s.change) && !!s.base_symbol_id;
  if (!live && !before) {
    return <p className="text-sm text-muted">A file-level change: there is no declaration to read. The file itself is listed under Changed files.</p>;
  }
  return (
    <div className="space-y-6">
      {live && <SymbolFacts n={n} head={head} symbolId={s.symbol_id} />}
      {live && <Relationships n={n} head={head} symbolId={s.symbol_id} />}
      {before && <BeforeSource symbolId={s.base_symbol_id} baseSha={baseSha} />}
      {live && <AfterSource n={n} head={head} symbolId={s.symbol_id} />}
    </div>
  );
}

function Section({ title, children }) {
  return <section className="space-y-2"><h3 className="text-sm font-medium">{title}</h3>{children}</section>;
}

function SymbolFacts({ n, head, symbolId }) {
  const q = usePrSymbol(n, head, symbolId, true);
  return (
    <Section title="Declaration (at the pull request head)">
      <QueryState query={q} rows={2}>
        {(env) => {
          const d = env.data;
          const params = d.parameters.map((p) => `${p.name}${p.type ? `: ${p.type}` : ""}${p.default ? ` = ${p.default}` : ""}`).join(", ");
          return (
            <Rows>
              <Row label="Signature"><span className="font-mono text-xs">{d.signature || "—"}</span></Row>
              <Row label="Parameters"><span className="font-mono text-xs">({params})</span></Row>
              <Row label="Return type">{d.return_type || <span className="text-subtle">Not declared</span>}</Row>
              <Row label="Inside">{d.parent ? <span className="font-mono text-xs">{d.parent.qualified_name}</span> : "Top level"}</Row>
              <Row label="Complexity">{d.complexity ?? "—"}</Row>
              <Row label="Calls made inside (as extracted)">{d.raw_call_count}</Row>
              <Row label="Docstring">{d.docstring ? <span className="whitespace-pre-wrap text-xs">{d.docstring}</span> : <span className="text-subtle">None</span>}</Row>
            </Rows>
          );
        }}
      </QueryState>
    </Section>
  );
}

function Relationships({ n, head, symbolId }) {
  const q = usePrRelationships(n, head, symbolId, true);
  return (
    <Section title="Relationships in this pull request">
      <QueryState query={q} rows={2}>
        {(env) => {
          const r = env.data;
          const unresolved = r.calls_out.filter((c) => !c.target).length;
          return (
            <div className="space-y-4">
              <div>
                <p className="mb-1.5 text-xs text-muted">Callers: who calls it ({r.callers.length}). Only calls a resolver tied to it; nothing is matched by name.</p>
                {r.callers.length === 0 ? <p className="text-sm text-subtle">No resolved callers.</p> : (
                  <ul className="space-y-1 text-sm">
                    {r.callers.map((c) => (
                      <li key={c.call_id} className="flex flex-wrap items-center gap-2">
                        <span className="font-mono text-xs">{ref(c.caller)}</span>
                        <span className="text-xs text-subtle">{where(c.caller)}{c.line ? `, calls on line ${c.line}` : ""}</span>
                        <StatusPill status={c.resolution} />
                        {c.overridden && <StatusBadge tone="ai">changed by this PR</StatusBadge>}
                      </li>
                    ))}
                  </ul>
                )}
              </div>
              <div>
                <p className="mb-1.5 text-xs text-muted">Calls out: what it calls ({r.calls_out.length}, of which {unresolved} unresolved).</p>
                {r.calls_out.length === 0 ? <p className="text-sm text-subtle">No calls.</p> : (
                  <ul className="space-y-1 text-sm">
                    {r.calls_out.map((c) => (
                      <li key={c.call_id} className="flex flex-wrap items-center gap-2">
                        <span className="font-mono text-xs">{c.callee_expr}</span>
                        <span className="text-xs text-subtle">→ {c.target ? `${ref(c.target)} (${where(c.target)})` : "no target"}</span>
                        <StatusPill status={c.resolution} />
                      </li>
                    ))}
                  </ul>
                )}
              </div>
              {(r.edges_in.length > 0 || r.edges_out.length > 0) && (
                <p className="text-xs text-muted">
                  Other relationships (inheritance, usage): {r.edges_out.length} outgoing, {r.edges_in.length} incoming.
                </p>
              )}
              {r.truncated && <Notice tone="warning" title="Cut by a limit">Not every relationship is listed.</Notice>}
            </div>
          );
        }}
      </QueryState>
    </Section>
  );
}

function BeforeSource({ symbolId, baseSha }) {
  const q = useSymbolSource(symbolId, 0, true);
  return (
    <Section title={`Before: main branch at ${shortSha(baseSha) || "the base"}`}>
      <p className="text-xs text-subtle">Read from the main branch snapshot this pull request was analysed against.</p>
      <QueryState query={q} rows={4}>{(env) => <SourceViewer slice={env.data} />}</QueryState>
    </Section>
  );
}

function AfterSource({ n, head, symbolId }) {
  const q = usePrSymbolSource(n, head, symbolId, true);
  return (
    <Section title={`After: pull request head ${shortSha(head)}`}>
      <QueryState query={q} rows={4}>{(env) => <SourceViewer slice={env.data} />}</QueryState>
    </Section>
  );
}

// ------------------------------------------------------------------------------------------------ impact

const IMPACT_STATE = { IMPACTED: ["warning", "Impacted"], UNCERTAIN: ["neutral", "Uncertain"] };
const CHANNEL = { CONTRACT: "through its signature", BEHAVIOR: "through its behaviour" };

export function ImpactTable({ nodes }) {
  return (
    <div className="overflow-x-auto rounded-md border border-line">
      <table className="w-full text-sm">
        <thead className="bg-surface-2"><tr>
          <th className={th}>State</th><th className={th}>Code</th><th className={th}>Location</th><th className={th}>Distance</th><th className={th}>How</th><th className={th}>Why</th>
        </tr></thead>
        <tbody className="divide-y divide-line">
          {nodes.map((x, i) => {
            const [tone, label] = IMPACT_STATE[x.state] || ["neutral", x.state];
            return (
              <tr key={`${x.node_ref}:${x.channel}:${i}`}>
                <td className={td}><StatusBadge tone={tone}>{label}</StatusBadge></td>
                <td className={`${td} font-mono text-xs`}>
                  {x.qualified_name || x.node_kind.toLowerCase()}
                  {x.is_seed && <span className="ml-2"><StatusBadge tone="ai">changed here</StatusBadge></span>}
                </td>
                <td className={`${td} font-mono text-xs`}>{x.file_path ? `${x.file_path}${x.start_line ? `:${x.start_line}` : ""}` : x.node_ref}</td>
                <td className={`${td} tabular-nums`}>{x.distance}</td>
                <td className={td}>{CHANNEL[x.channel] || x.channel}</td>
                <td className={`${td} text-xs text-muted`}>{x.reason || "—"}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ re-resolved references

const sameTarget = (o) => o.base_resolution === o.resolution && (o.base_target?.symbol_id ?? null) === (o.target?.symbol_id ?? null);

export function OverridesTable({ rows }) {
  const unchanged = rows.filter(sameTarget).length;
  return (
    <div className="space-y-2">
      {unchanged > 0 && (
        <p className="text-xs text-muted">
          {unchanged} of {rows.length} resolve to the same target as on the main branch. They were re-checked because their file depends on a changed
          file, but their result did not change.
        </p>
      )}
      <div className="overflow-x-auto rounded-md border border-line">
        <table className="w-full text-sm">
          <thead className="bg-surface-2"><tr>
            <th className={th}>Kind</th><th className={th}>Reference</th><th className={th}>Location</th><th className={th}>Main branch</th><th className={th}>This pull request</th>
          </tr></thead>
          <tbody className="divide-y divide-line">
            {rows.map((o) => (
              <tr key={`${o.kind}:${o.ref_id}`}>
                <td className={td}>{o.kind.toLowerCase()}</td>
                <td className={`${td} font-mono text-xs`}>{o.name || "—"}</td>
                <td className={`${td} font-mono text-xs`}>{o.file_path}{o.line ? `:${o.line}` : ""}</td>
                <td className={td}><span className="font-mono text-xs">{ref(o.base_target)}</span> <StatusPill status={o.base_resolution} /></td>
                <td className={td}>
                  <span className="font-mono text-xs">{ref(o.target)}</span> <StatusPill status={o.resolution} />
                  {sameTarget(o) && <span className="ml-1 text-xs text-subtle">(unchanged)</span>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ the author's intent

const INTENT_WHY = {
  NO_INSTALLATION: "This repository has no GitHub App installation, so PatchProof cannot read it from GitHub.",
  GITHUB_NOT_FOUND: "GitHub does not know this pull request (it may have been deleted).",
  GITHUB_UNAVAILABLE: "GitHub could not be reached right now. The review agent then judges the change from the code alone.",
};

/**
 * What the author says the pull request does, as GitHub has it now. It is the author's own text: shown as plain text (React
 * escapes it; nothing is rendered as HTML or Markdown) and labelled as a claim, the same way the review agent is told to read it.
 */
export function AuthorIntent({ query }) {
  return (
    <QueryState query={query} rows={3}>
      {(res) => {
        const m = res.metadata;
        if (!m) {
          return <Notice tone="neutral" title="Description not available">{INTENT_WHY[res.error] || `Not available (${res.error || "unknown"}).`}</Notice>;
        }
        const more = m.commits_total > m.commits.length ? m.commits_total - m.commits.length : 0;
        return (
          <div className="space-y-4">
            <div className="flex flex-wrap items-center gap-2 text-sm text-muted">
              <span>by <span className="text-fg">{m.author || "unknown"}</span></span>
              <span aria-hidden="true">·</span>
              <span className="font-mono text-xs">{m.head_ref || "?"} → {m.base_ref || "?"}</span>
              {m.draft && <StatusBadge tone="neutral">Draft</StatusBadge>}
              {m.state === "closed" && <StatusBadge tone="neutral">Closed</StatusBadge>}
            </div>
            {m.head_matches_layer === false && (
              <Notice tone="warning" title="GitHub has a newer commit">
                The pull request on GitHub is at {shortSha(m.head_sha)}, newer than the analysed commit. This description may describe
                code that is not analysed yet; the analysis is updated when the new commit is processed.
              </Notice>
            )}
            <div>
              <h3 className="mb-1 text-sm font-medium">{m.title || "(no title)"}</h3>
              {m.body
                ? <p className="whitespace-pre-wrap break-words text-sm">{m.body}</p>
                : <p className="text-sm text-subtle">The author wrote no description.</p>}
              {m.body_truncated && <p className="mt-1 text-xs text-subtle">Cut to a size limit; the full text is on GitHub.</p>}
            </div>
            {m.commits.length > 0 && (
              <div>
                <h3 className="mb-1 text-sm font-medium">Commits ({m.commits_total})</h3>
                <ul className="space-y-1 text-sm">
                  {m.commits.map((c) => (
                    <li key={c.sha} className="flex gap-2">
                      <span className="font-mono text-xs text-muted">{c.sha.slice(0, 7)}</span>
                      <span className="break-words">{c.message.split("\n")[0]}</span>
                    </li>
                  ))}
                </ul>
                {more > 0 && <p className="mt-1 text-xs text-subtle">{more} more commit(s) on GitHub.</p>}
              </div>
            )}
            <p className="text-xs text-subtle">Written by the pull request author. PatchProof checks the code against it; it is not taken as fact.</p>
          </div>
        );
      }}
    </QueryState>
  );
}

// ------------------------------------------------------------------------------------------------ what an agent gets

const AVAILABLE = [
  "Pull request title, description, author, branches and commit messages (read live from GitHub)",
  "Changed files, with language and parsing quality",
  "Changed declarations and the kind of change (added, removed, signature, body)",
  "Signature, parameters, return type, docstring and complexity of each changed declaration",
  "Code of each changed declaration before (main branch) and after (pull request head)",
  "Callers and callees in the pull request, each EXACT or INFERRED, and unresolved calls by name",
  "References elsewhere that resolve differently because of this pull request",
  "Impact analysis: code that may be affected, how far away, and through what",
];
const NOT_AVAILABLE = [
  "Which existing tests cover a changed declaration (no test-to-code mapping yet)",
  "Test results on the base and the head (no sandbox yet)",
  "Findings of other review agents (only the Logic Agent runs today; its findings are listed under AI reviews)",
];

export function AgentContextChecklist() {
  return (
    <div className="grid gap-4 md:grid-cols-2">
      <div>
        <h3 className="mb-2 text-sm font-medium">Available now</h3>
        <ul className="space-y-1.5 text-sm">
          {AVAILABLE.map((t) => <li key={t} className="flex gap-2"><StatusBadge tone="success">Yes</StatusBadge><span>{t}</span></li>)}
        </ul>
      </div>
      <div>
        <h3 className="mb-2 text-sm font-medium">Not available yet</h3>
        <ul className="space-y-1.5 text-sm">
          {NOT_AVAILABLE.map((t) => <li key={t} className="flex gap-2"><StatusBadge tone="neutral">No</StatusBadge><span>{t}</span></li>)}
        </ul>
      </div>
    </div>
  );
}
