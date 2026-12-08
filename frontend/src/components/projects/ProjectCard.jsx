import { Link } from "react-router-dom";
import { Code2, GitBranch, GitCommit, Lock, Globe, Clock } from "lucide-react";

import { IndexStatusBadge } from "../common/StatusBadge";
import { ownerOf, shortSha, timeAgo } from "../../utils/format";

function Meta({ icon: Icon, children, title }) {
  return (
    <span className="inline-flex items-center gap-1.5" title={title}>
      <Icon size={13} className="text-subtle" aria-hidden="true" /> {children}
    </span>
  );
}

/** One connected repository. `layout` = "grid" (card) or "list" (row). */
export function ProjectCard({ project, layout = "grid" }) {
  const { repo, status } = project;
  const state = status?.state ?? "NOT_STARTED";
  const sha = shortSha(status?.commit_sha);
  const scanned = timeAgo(status?.ready_at || status?.last_fetched_at);
  const to = `/projects/${project.id}`;

  const meta = (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 text-xs text-muted">
      {repo.language && <Meta icon={Code2}>{repo.language}</Meta>}
      <Meta icon={repo.private ? Lock : Globe}>{repo.private ? "Private" : "Public"}</Meta>
      {repo.default_branch && <Meta icon={GitBranch}>{repo.default_branch}</Meta>}
      {sha && <Meta icon={GitCommit} title={status.commit_sha}><span className="font-mono">{sha}</span></Meta>}
      <Meta icon={Clock}>{scanned ? `Scanned ${scanned}` : "Not scanned yet"}</Meta>
    </div>
  );

  if (layout === "list") {
    return (
      <Link to={to} className="flex flex-wrap items-center gap-x-6 gap-y-2 rounded-lg border border-line bg-surface px-4 py-3 transition-colors hover:border-line-strong">
        <div className="min-w-0 flex-1 basis-60">
          <div className="truncate font-medium">{repo.full_name}</div>
          <div className="truncate text-xs text-muted">{repo.description || "No description provided."}</div>
        </div>
        {meta}
        <IndexStatusBadge state={state} />
      </Link>
    );
  }

  return (
    <Link to={to} className="group flex flex-col rounded-lg border border-line bg-surface p-5 transition-colors hover:border-line-strong">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="text-xs text-subtle">{ownerOf(repo.full_name)}</div>
          <h3 className="break-words font-medium">{repo.name}</h3>
        </div>
        <span className="shrink-0"><IndexStatusBadge state={state} /></span>
      </div>
      <p className="mt-2 line-clamp-2 min-h-10 text-sm text-muted">{repo.description || "No description provided."}</p>
      <div className="mt-4">{meta}</div>
      <div className="mt-4 text-[13px] font-medium text-muted group-hover:text-fg">Open Project →</div>
    </Link>
  );
}
