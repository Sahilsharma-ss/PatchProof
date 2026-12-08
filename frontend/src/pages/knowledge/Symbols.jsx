import { Sigma } from "lucide-react";
import { useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { Notice } from "../../components/common/feedback";
import { useProject } from "../../components/layout/ProjectLayout";
import { SearchInput, Select } from "../../components/common/SearchInput";
import { ParseBadge } from "../../components/retrieval/Badges";
import { Pager } from "../../components/retrieval/Pager";
import { QueryState } from "../../components/retrieval/QueryState";
import { SymbolDetail } from "../../components/retrieval/SymbolDetail";
import { TypeBadge } from "../../components/retrieval/SymbolViews";
import { useDebouncedValue } from "../../hooks/useDebouncedValue";
import { useScope, useSummary, useSymbolSearch } from "../../hooks/retrieval";

const PAGE = 25;
const MODES = [["auto", "Smart match"], ["exact", "Exact name"], ["prefix", "Starts with"], ["substring", "Contains"], ["fuzzy", "Similar spelling"], ["text", "Words in name, signature, docs"]];

export default function Symbols() {
  const { project } = useProject();
  const { ready } = useScope();
  const base = `/projects/${project.id}`;
  const [params, setParams] = useSearchParams();
  const symbolId = params.get("symbol") || "";

  const [text, setText] = useState(params.get("q") || "");
  const [prefixText, setPrefixText] = useState("");
  const [mode, setMode] = useState("auto");
  const [type, setType] = useState("");
  const [language, setLanguage] = useState("");
  const [tests, setTests] = useState("");
  const [offset, setOffset] = useState(0);

  const q = useDebouncedValue(text.trim(), 300);
  const pathPrefix = useDebouncedValue(prefixText.trim(), 300);
  const summary = useSummary();
  const counts = summary.data?.data.counts;

  const search = useMemo(() => ({
    q, mode, type: type || undefined, language: language || undefined, path_prefix: pathPrefix || undefined,
    is_test: tests === "" ? undefined : tests === "only", limit: PAGE, offset,
  }), [q, mode, type, language, pathPrefix, tests, offset]);
  const fuzzyTooShort = mode === "fuzzy" && q.length > 0 && q.length < 3;
  const results = useSymbolSearch(search, ready && !fuzzyTooShort);

  const reset = (setter) => (v) => { setter(v); setOffset(0); };
  const select = (id) => setParams((prev) => { const n = new URLSearchParams(prev); if (id) n.set("symbol", id); else n.delete("symbol"); return n; });
  const opt = (obj, all) => [{ value: "", label: all }, ...Object.keys(obj || {}).sort().map((k) => ({ value: k, label: `${k.toLowerCase() === k ? k : k.toLowerCase()} (${obj[k]})` }))];

  return (
    <div className="space-y-6">
      <header>
        <h1 className="text-2xl font-semibold tracking-tight">Symbols</h1>
        <p className="mt-1 max-w-2xl text-sm text-muted">Search the functions, classes and methods extracted from {project.repo.name}. Search is by name and path; it does not understand meaning.</p>
      </header>

      {!ready ? (
        <Notice tone="info" title="Nothing to search yet">This repository has no finished index ({project.status?.state ?? "NOT_STARTED"}).</Notice>
      ) : (
        <>
          <section aria-label="Search filters" className="grid gap-2 sm:grid-cols-2 lg:grid-cols-6">
            <SearchInput className="sm:col-span-2" value={text} onChange={reset(setText)} label="Symbol name" placeholder="Search symbol names…" />
            <Select label="Match mode" value={mode} onChange={reset(setMode)} options={MODES.map(([value, label]) => ({ value, label }))} />
            <Select label="Symbol kind" value={type} onChange={reset(setType)} options={opt(counts?.symbols_by_type, "All kinds")} />
            <Select label="Language" value={language} onChange={reset(setLanguage)} options={opt(counts?.files_by_language, "All languages")} />
            <Select label="Test code" value={tests} onChange={reset(setTests)} options={[{ value: "", label: "Tests and code" }, { value: "only", label: "Tests only" }, { value: "exclude", label: "Exclude tests" }]} />
            <SearchInput className="sm:col-span-2" value={prefixText} onChange={reset(setPrefixText)} label="Path prefix" placeholder="Limit to a directory, e.g. src/api" />
          </section>

          {fuzzyTooShort && <Notice tone="info" title="Type at least 3 characters for similar-spelling search" />}

          <div className="grid gap-4 xl:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
            <section aria-label="Results" className="min-w-0">
              {!q ? (
                <p className="rounded-lg border border-dashed border-line-strong p-8 text-center text-sm text-muted"><Sigma className="mx-auto mb-2" size={20} aria-hidden="true" />Type a name to search {counts ? `${counts.symbols_total} symbols` : "symbols"}.</p>
              ) : (
                <QueryState query={results} isEmpty={(e) => e.data.length === 0} empty={{ title: "No symbols match", children: "Try another match mode, or remove a filter." }}>
                  {(env) => (
                    <>
                      <ul className="divide-y divide-line rounded-lg border border-line bg-surface" aria-label="Matching symbols">
                        {env.data.map((s) => (
                          <li key={s.symbol_id}>
                            <button type="button" onClick={() => select(s.symbol_id)} aria-current={symbolId === s.symbol_id}
                              className={`block w-full px-3 py-2.5 text-left hover:bg-surface-2 ${symbolId === s.symbol_id ? "bg-info-soft" : ""}`}>
                              <span className="flex items-center gap-2"><span className="font-mono text-sm font-medium">{s.name}</span><TypeBadge type={s.type} />{s.parse.status !== "PARSED" && <ParseBadge status={s.parse.status} />}</span>
                              <span className="mt-0.5 block break-all font-mono text-xs text-muted">{s.qualified_name}</span>
                              <span className="block break-all text-xs text-subtle">{s.file_path}{s.start_line ? `:${s.start_line}` : ""}</span>
                            </button>
                          </li>
                        ))}
                      </ul>
                      <Pager page={env.page} onOffset={setOffset} busy={results.isFetching} />
                    </>
                  )}
                </QueryState>
              )}
            </section>
            <section aria-label="Symbol details" className="min-w-0">
              {symbolId
                ? <SymbolDetail symbolId={symbolId} projectBase={base} onSelectSymbol={select} />
                : <p className="rounded-lg border border-dashed border-line-strong p-8 text-center text-sm text-muted">Select a symbol to see its details, source and raw calls. <Link className="text-brand underline" to={`${base}/knowledge-base`}>Or browse files</Link>.</p>}
            </section>
          </div>
        </>
      )}
    </div>
  );
}
