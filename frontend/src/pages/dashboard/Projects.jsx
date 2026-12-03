import { useMemo, useState } from "react";
import { LayoutGrid, List, Plus } from "lucide-react";

import { LinkButton } from "../../components/common/Button";
import { EmptyState, ErrorState, Skeleton } from "../../components/common/feedback";
import { SearchInput, Select } from "../../components/common/SearchInput";
import { ProjectCard } from "../../components/projects/ProjectCard";
import { useAsync } from "../../hooks/useAsync";
import { listProjects } from "../../services/projectService";
import { CreateProjectCard } from "./Dashboard";
import { FolderGit2 } from "lucide-react";

const SORTS = [
  { value: "scanned", label: "Recently scanned" },
  { value: "name", label: "Name" },
];

export default function Projects() {
  const { data, error, loading, reload } = useAsync((signal) => listProjects(signal), []);
  const [query, setQuery] = useState("");
  const [language, setLanguage] = useState("all");
  const [state, setState] = useState("all");
  const [sort, setSort] = useState("scanned");
  const [layout, setLayout] = useState("grid");

  const connected = useMemo(() => (data || []).filter((p) => p.connected), [data]);
  const languages = useMemo(
    () => [...new Set(connected.map((p) => p.repo.language).filter(Boolean))].sort(),
    [connected],
  );

  const visible = useMemo(() => {
    const q = query.trim().toLowerCase();
    const list = connected.filter((p) => {
      if (language !== "all" && p.repo.language !== language) return false;
      if (state !== "all" && p.status?.state !== state) return false;
      return !q || p.repo.full_name.toLowerCase().includes(q) || (p.repo.description || "").toLowerCase().includes(q);
    });
    const when = (p) => new Date(p.status?.ready_at || p.status?.last_fetched_at || 0).getTime();
    return list.sort((a, b) => (sort === "name" ? a.repo.full_name.localeCompare(b.repo.full_name) : when(b) - when(a)));
  }, [connected, query, language, state, sort]);

  return (
    <div className="space-y-6">
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Projects</h1>
          <p className="mt-1 text-sm text-muted">Repositories you have connected to PatchProof.</p>
        </div>
        <LinkButton to="/projects/new" variant="primary"><Plus size={15} aria-hidden="true" /> Create New Project</LinkButton>
      </header>

      <div className="flex flex-wrap items-center gap-2">
        <SearchInput value={query} onChange={setQuery} placeholder="Search projects" label="Search projects" className="w-full sm:w-64" />
        <Select label="Filter by language" value={language} onChange={setLanguage} className="w-40"
          options={[{ value: "all", label: "All languages" }, ...languages.map((l) => ({ value: l, label: l }))]} />
        <Select label="Filter by indexing status" value={state} onChange={setState} className="w-44"
          options={[
            { value: "all", label: "All statuses" }, { value: "READY", label: "Indexed" },
            { value: "SCANNING", label: "Scanning" }, { value: "PREPARING", label: "Preparing" },
            { value: "FAILED", label: "Failed" },
          ]} />
        <Select label="Sort" value={sort} onChange={setSort} options={SORTS} className="w-44" />
        <div className="ml-auto flex rounded-md border border-line-strong p-0.5" role="group" aria-label="Layout">
          {[["grid", LayoutGrid, "Grid view"], ["list", List, "List view"]].map(([key, Icon, label]) => (
            <button
              key={key}
              type="button"
              onClick={() => setLayout(key)}
              aria-label={label}
              aria-pressed={layout === key}
              className={`flex h-8 w-8 items-center justify-center rounded ${layout === key ? "bg-surface-2 text-fg" : "text-muted hover:text-fg"}`}
            >
              <Icon size={15} aria-hidden="true" />
            </button>
          ))}
        </div>
      </div>

      {error ? (
        <ErrorState title="Could not load your projects" message={error.message} onRetry={reload} />
      ) : loading ? (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3" aria-busy="true">
          {[0, 1, 2].map((i) => <Skeleton key={i} className="h-48" />)}
        </div>
      ) : connected.length === 0 ? (
        <EmptyState icon={FolderGit2} title="No projects yet"
          action={<LinkButton to="/projects/new" variant="primary">Create New Project</LinkButton>}>
          Connect a repository to build its knowledge base.
        </EmptyState>
      ) : visible.length === 0 ? (
        <EmptyState icon={FolderGit2} title="No projects match these filters">Try clearing the search or a filter.</EmptyState>
      ) : layout === "grid" ? (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {visible.map((p) => <ProjectCard key={p.id} project={p} />)}
          <CreateProjectCard />
        </div>
      ) : (
        <div className="space-y-2">
          {visible.map((p) => <ProjectCard key={p.id} project={p} layout="list" />)}
        </div>
      )}

      <p className="text-xs text-subtle">
        Sorting by creation date needs the backend to return it; projects are currently ordered by last scan.
      </p>
    </div>
  );
}
