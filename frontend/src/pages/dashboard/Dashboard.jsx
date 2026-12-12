import { Link } from "react-router-dom";
import { Bot, Bug, FlaskConical, FolderGit2, Gauge, GitPullRequest, Plus, ShieldAlert, TriangleAlert } from "lucide-react";

import { ActivityTimeline } from "../../components/common/ActivityTimeline";
import { eventsFromProject } from "../../utils/activity";
import { LinkButton } from "../../components/common/Button";
import { EmptyState, ErrorState, Notice, Skeleton } from "../../components/common/feedback";
import { MetricCard } from "../../components/common/MetricCard";
import { Card } from "../../components/common/Card";
import { AgentUsageTable, AttentionList, StatusCounts, UsageMeters } from "../../components/usage/Usage";
import { windowLabel } from "../../utils/usage";
import { useMyUsage } from "../../hooks/usage";
import { ProjectCard } from "../../components/projects/ProjectCard";
import { useAuth } from "../../context/AuthContext";
import { useAsync } from "../../hooks/useAsync";
import { listProjects } from "../../services/projectService";

export function CreateProjectCard() {
  return (
    <Link
      to="/projects/new"
      className="flex min-h-48 flex-col items-center justify-center gap-2 rounded-lg border border-dashed border-line-strong p-5 text-muted transition-colors hover:border-brand hover:text-fg"
    >
      <span className="flex h-10 w-10 items-center justify-center rounded-full bg-surface-2">
        <Plus size={20} aria-hidden="true" />
      </span>
      <span className="font-medium">Create New Project</span>
    </Link>
  );
}

export default function Dashboard() {
  const { user } = useAuth();
  const { data, error, loading, reload } = useAsync((signal) => listProjects(signal), []);
  const usage = useMyUsage();
  const u = usage.data?.available ? usage.data : null;

  const all = data || [];
  const connected = all.filter((p) => p.connected);
  const events = connected
    .flatMap(eventsFromProject)
    .sort((a, b) => new Date(b.at) - new Date(a.at))
    .slice(0, 8);

  const overview = loading
    ? "Loading your repositories..."
    : `${connected.length} connected ${connected.length === 1 ? "repository" : "repositories"} of ${all.length} available to PatchProof.`;

  return (
    <div className="space-y-10">
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <p className="text-sm text-muted">Personal workspace</p>
          <h1 className="text-2xl font-semibold tracking-tight">Welcome back, {user?.name || user?.login}</h1>
          <p className="mt-1 text-sm text-muted">{overview}</p>
        </div>
        <LinkButton to="/projects/new" variant="primary">
          <Plus size={15} aria-hidden="true" /> Create New Project
        </LinkButton>
      </header>

      <section aria-label="Summary">
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
          <MetricCard label="Connected repositories" icon={FolderGit2} value={connected.length} loading={loading} />
          <MetricCard label="Active pull requests" icon={GitPullRequest} />
          <MetricCard label={u ? `Completed review runs ${windowLabel(u)}` : "Completed review runs"} icon={FlaskConical}
            value={u ? u.review_statuses.COMPLETED : undefined} loading={usage.isPending} />
          <MetricCard label="Suspected findings" icon={ShieldAlert} value={u?.findings ? u.findings.SUSPECTED : undefined}
            loading={usage.isPending} hint={u?.findings ? "Evidence confirmed at the pinned commit; not executed" : undefined} />
          <MetricCard label="Verified findings" icon={Bug} />
        </div>
        <p className="mt-2 text-xs text-subtle">
          Verified findings need execution-based verification, which is not built yet. Pull request metrics appear once
          that feature is available in the backend.
        </p>
      </section>

      <section aria-labelledby="agent-usage" className="space-y-3">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h2 id="agent-usage" className="flex items-center gap-2 text-lg font-semibold tracking-tight">
            <Gauge size={17} aria-hidden="true" /> Agent usage{u ? ` ${windowLabel(u)}` : ""}
          </h2>
          {u && <StatusCounts statuses={u.review_statuses} />}
        </div>
        {usage.isError ? (
          <ErrorState title="Could not load agent usage" message={usage.error.message} onRetry={usage.refetch} />
        ) : usage.isPending ? (
          <Skeleton className="h-24" />
        ) : !u ? (
          <Notice tone="neutral" title="Agent usage is not recorded yet">{usage.data?.detail}</Notice>
        ) : (
          <>
            <UsageMeters report={u} />
            <p className="text-xs text-subtle">
              Reviews you started, across all repositories. Limits are enforced by the backend before each model call.
            </p>
            <Card id="usage-by-agent" title="By agent" icon={Bot}><AgentUsageTable rows={u.by_agent} /></Card>
            {u.needs_attention && (
              <Card id="usage-attention" title="Reviews that did not complete" icon={TriangleAlert}>
                <AttentionList items={u.needs_attention} />
              </Card>
            )}
          </>
        )}
      </section>

      <section aria-labelledby="my-projects">
        <div className="mb-4 flex items-center justify-between">
          <h2 id="my-projects" className="text-lg font-semibold tracking-tight">My Projects</h2>
          {connected.length > 0 && <Link to="/projects" className="text-sm text-muted hover:text-fg">View all →</Link>}
        </div>

        {error ? (
          <ErrorState title="Could not load your projects" message={error.message} onRetry={reload} />
        ) : loading ? (
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3" aria-busy="true">
            {[0, 1, 2].map((i) => <Skeleton key={i} className="h-48" />)}
          </div>
        ) : connected.length === 0 ? (
          <EmptyState
            icon={FolderGit2}
            title="Your first repository is waiting to be reviewed."
            action={<LinkButton to="/projects/new" variant="primary">Create New Project</LinkButton>}
          >
            Choose a repository from your GitHub account. PatchProof clones it, parses it, and builds its
            knowledge base. You can watch each step as it happens.
          </EmptyState>
        ) : (
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {connected.slice(0, 5).map((p) => <ProjectCard key={p.id} project={p} />)}
            <CreateProjectCard />
          </div>
        )}
      </section>

      <section aria-labelledby="recent-activity">
        <h2 id="recent-activity" className="mb-4 text-lg font-semibold tracking-tight">Recent activity</h2>
        {loading ? (
          <Skeleton className="h-24" />
        ) : events.length === 0 ? (
          <Notice tone="neutral" title="No activity yet">
            Repository connections, scans and reviews will appear here.
          </Notice>
        ) : (
          <>
            <ActivityTimeline events={events} />
            <p className="mt-4 text-xs text-subtle">
              Built from repository status only. Pull request and review events need backend support.
            </p>
          </>
        )}
      </section>
    </div>
  );
}
