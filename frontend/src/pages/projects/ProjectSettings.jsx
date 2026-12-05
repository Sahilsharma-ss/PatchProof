import { Link } from "react-router-dom";
import { Database, GitBranch, Plug, RefreshCw, Settings, ShieldCheck, TriangleAlert } from "lucide-react";

import { Button, LinkButton } from "../../components/common/Button";
import { Card, Row, Rows, Unavailable } from "../../components/common/Card";
import { ErrorState } from "../../components/common/feedback";
import { IndexStatusBadge, StatusBadge } from "../../components/common/StatusBadge";
import { useProject } from "../../components/layout/ProjectLayout";
import { GITHUB_APP_URL } from "../../config/env";
import { useAuth } from "../../context/AuthContext";
import { useRescan } from "../../hooks/useRescan";
import { fullDate, shortSha, timeAgo } from "../../utils/format";

const REVIEW_SETTINGS = [
  "Automatic pull request reviews",
  "Enabled review agents (security, logic, regression)",
  "Review severity threshold",
  "Maximum findings per review",
  "Review execution budget",
  "Publish review comments to GitHub",
];

const VERIFICATION_SETTINGS = [
  "Automatic test generation",
  "Test execution timeout",
  "Supported test frameworks",
  "Verification execution budget",
];

/** A setting that exists in the product plan but has no backend yet: shown, disabled, labelled. */
function PlannedSetting({ label }) {
  return (
    <li className="flex items-center justify-between gap-4 py-2.5 text-sm text-muted">
      <label className="flex items-center gap-3"><input type="checkbox" disabled /> {label}</label>
      <StatusBadge tone="neutral">Planned</StatusBadge>
    </li>
  );
}

export default function ProjectSettings() {
  const { project, reload } = useProject();
  const { repo, status } = project;
  const { user } = useAuth();
  const { busy, error, run } = useRescan(project.id, reload);
  const active = status?.state === "PREPARING" || status?.state === "SCANNING";
  const scan = status?.last_scan;

  return (
    <div className="max-w-3xl space-y-6">
      <header>
        <h1 className="text-2xl font-semibold tracking-tight">Project settings</h1>
        <p className="mt-1 text-sm text-muted">{repo.full_name}</p>
      </header>

      <Card id="general" title="General" icon={Settings}>
        <Rows>
          <Row label="Project name">{repo.name}</Row>
          <Row label="Description">{repo.description || <Unavailable why="Not provided" />}</Row>
          <Row label="Repository URL"><span className="font-mono text-[13px]">{repo.html_url}</span></Row>
          <Row label="Default branch"><span className="inline-flex items-center gap-1.5 font-mono"><GitBranch size={13} aria-hidden="true" />{repo.default_branch}</span></Row>
        </Rows>
        <p className="mt-3 text-xs text-subtle">
          These come from the GitHub repository. Editing a custom project name and description is planned.
        </p>
      </Card>

      <Card id="github" title="GitHub integration" icon={Plug}>
        <Rows>
          <Row label="Connected GitHub account">@{user.login}</Row>
          <Row label="GitHub App installation">
            <StatusBadge tone="success">Repository accessible</StatusBadge>
          </Row>
          <Row label="Last fetched from GitHub">
            {status?.last_fetched_at ? <span title={fullDate(status.last_fetched_at)}>{timeAgo(status.last_fetched_at)}</span> : <Unavailable why="Never" />}
          </Row>
          <Row label="Webhook status"><Unavailable /></Row>
          <Row label="Integration health">
            {project.statusError
              ? <StatusBadge tone="warning">Could not check status</StatusBadge>
              : <StatusBadge tone="success">Reachable</StatusBadge>}
          </Row>
        </Rows>
        <div className="mt-4 flex flex-wrap gap-2">
          {GITHUB_APP_URL ? (
            <LinkButton href={GITHUB_APP_URL} variant="secondary" size="sm">Manage repository permissions</LinkButton>
          ) : (
            <Button variant="secondary" size="sm" disabled title="Set VITE_GITHUB_APP_URL to enable this link">
              Manage repository permissions
            </Button>
          )}
          <Link to="/settings/integrations" className="inline-flex h-8 items-center px-2 text-[13px] text-muted hover:text-fg">
            Account integrations →
          </Link>
        </div>
      </Card>

      <Card id="indexing" title="Repository indexing" icon={Database} action={<IndexStatusBadge state={status?.state ?? "NOT_STARTED"} />}>
        <Rows>
          <Row label="Last indexed commit">
            {status?.commit_sha ? <span className="font-mono" title={status.commit_sha}>{shortSha(status.commit_sha)}</span> : <Unavailable why="Not indexed yet" />}
          </Row>
          <Row label="Last scan">
            {scan ? <span>{scan.status.toLowerCase().replaceAll("_", " ")} · {timeAgo(scan.completed_at || scan.started_at)}</span> : <Unavailable why="None" />}
          </Row>
          <Row label="Scan history"><Link to={`/projects/${project.id}/scans`} className="underline-offset-4 hover:underline">View scans</Link></Row>
          <Row label="Indexing configuration"><Unavailable why="Planned" /></Row>
        </Rows>
        {error && <div className="mt-4"><ErrorState title="Could not start a scan" message={error} onRetry={run} /></div>}
        <div className="mt-4">
          <Button variant="secondary" size="sm" onClick={run} loading={busy} disabled={active}>
            {!busy && <RefreshCw size={13} aria-hidden="true" />} Manual rescan
          </Button>
          <Button variant="secondary" size="sm" className="ml-2" onClick={() => run({ full: true })} loading={busy} disabled={active}
            title="Rebuild the whole index from scratch; the current index keeps serving until the new one replaces it">
            Full rebuild
          </Button>
        </div>
      </Card>

      <Card id="review" title="Review configuration" icon={ShieldCheck} action={<StatusBadge tone="neutral">Planned</StatusBadge>}>
        <ul className="divide-y divide-line">{REVIEW_SETTINGS.map((s) => <PlannedSetting key={s} label={s} />)}</ul>
      </Card>

      <Card id="verification" title="Verification configuration" icon={ShieldCheck} action={<StatusBadge tone="neutral">Planned</StatusBadge>}>
        <ul className="divide-y divide-line">{VERIFICATION_SETTINGS.map((s) => <PlannedSetting key={s} label={s} />)}</ul>
      </Card>

      <section aria-labelledby="danger" className="rounded-lg border border-danger/30 p-5">
        <div className="flex items-center justify-between gap-3">
          <h2 id="danger" className="flex items-center gap-2 font-medium text-danger">
            <TriangleAlert size={16} aria-hidden="true" /> Danger zone
          </h2>
          <StatusBadge tone="neutral">Planned</StatusBadge>
        </div>
        <p className="mt-2 text-sm text-muted">
          These actions need backend support and will each ask for confirmation. Removing a PatchProof project never
          deletes the GitHub repository, and shared data other authorized users still need is kept.
        </p>
        <div className="mt-4 flex flex-wrap gap-2">
          <Button variant="danger" size="sm" disabled>Disconnect repository</Button>
          <Button variant="danger" size="sm" disabled>Remove knowledge data</Button>
          <Button variant="danger" size="sm" disabled>Delete project</Button>
        </div>
      </section>
    </div>
  );
}
