import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  AlertCircle, Check, CheckCircle2, Circle, Code2, ExternalLink, FolderGit2, GitBranch, Globe, Info,
  Loader2, Lock, RefreshCw, XCircle,
} from "lucide-react";

import { Button, LinkButton } from "../../components/common/Button";
import { EmptyState, ErrorState, Notice, Skeleton } from "../../components/common/feedback";
import { GitHubIcon } from "../../components/common/icons";
import { SearchInput, Select } from "../../components/common/SearchInput";
import { IndexStatusBadge, StatusBadge } from "../../components/common/StatusBadge";
import { GITHUB_APP_URL } from "../../config/env";
import { useAuth } from "../../context/AuthContext";
import { useAsync } from "../../hooks/useAsync";
import { listProjects } from "../../services/projectService";
import { cloneRepository, getRepositoryStatus } from "../../services/repositoryService";
import { durationBetween, nf, ownerOf, shortSha } from "../../utils/format";

const STEPS = ["Connect GitHub", "Select repository", "Configure", "Initialize", "Complete"];

function Stepper({ step }) {
  return (
    <ol className="flex flex-wrap gap-x-6 gap-y-2" aria-label="Onboarding steps">
      {STEPS.map((label, i) => {
        const n = i + 1;
        const done = n < step;
        const active = n === step;
        return (
          <li key={label} aria-current={active ? "step" : undefined} className="flex items-center gap-2 text-sm">
            <span
              className={`flex h-6 w-6 items-center justify-center rounded-full text-xs font-medium ${
                done ? "bg-success-soft text-success" : active ? "bg-fg text-bg" : "bg-surface-2 text-subtle"
              }`}
            >
              {done ? <Check size={13} aria-hidden="true" /> : n}
            </span>
            <span className={active ? "font-medium" : done ? "text-muted" : "text-subtle"}>{label}</span>
          </li>
        );
      })}
    </ol>
  );
}

/* ------------------------------------------------------------------ step 1 */

function StepConnect({ user, projects, error, loading, onNext }) {
  const count = projects?.length ?? 0;
  const installation = loading
    ? { tone: "neutral", text: "Checking..." }
    : error
      ? { tone: "warning", text: "Could not check" }
      : count > 0
        ? { tone: "success", text: `Installed · ${count} ${count === 1 ? "repository" : "repositories"} accessible` }
        : { tone: "warning", text: "No repositories accessible" };

  return (
    <div className="space-y-5">
      <div className="rounded-lg border border-line bg-surface p-5">
        <div className="flex items-center gap-4">
          <span className="flex h-10 w-10 items-center justify-center rounded-full bg-surface-2"><GitHubIcon size={20} /></span>
          <div className="min-w-0 flex-1">
            <div className="font-medium">@{user.login}</div>
            <div className="text-sm text-muted">Signed in with GitHub</div>
          </div>
          <StatusBadge tone="success">Connected</StatusBadge>
        </div>

        <div className="mt-5 flex flex-wrap items-center justify-between gap-3 border-t border-line pt-5">
          <div>
            <div className="text-sm font-medium">PatchProof GitHub App</div>
            <div className="text-sm text-muted">Decides which repositories PatchProof may read.</div>
          </div>
          <StatusBadge tone={installation.tone}>{installation.text}</StatusBadge>
        </div>
        <div className="mt-4">
          {GITHUB_APP_URL ? (
            <LinkButton href={GITHUB_APP_URL} variant="secondary" size="sm">
              Manage repository permissions <ExternalLink size={13} aria-hidden="true" />
            </LinkButton>
          ) : (
            <Button variant="secondary" size="sm" disabled title="Set VITE_GITHUB_APP_URL to enable this link">
              Manage repository permissions
            </Button>
          )}
        </div>
      </div>

      {!loading && !error && count === 0 && (
        <Notice tone="warning" icon={AlertCircle} title="No repositories are available yet">
          Install the PatchProof GitHub App on your account and grant it access to at least one repository, then refresh.
        </Notice>
      )}
      <div className="flex justify-end">
        <Button variant="primary" onClick={onNext}>Continue</Button>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ step 2 */

function StepSelect({ projects, error, loading, reload, selectedId, onSelect, onNext }) {
  const [query, setQuery] = useState("");
  const [visibility, setVisibility] = useState("all");
  const [owner, setOwner] = useState("all");
  const [language, setLanguage] = useState("all");

  const list = useMemo(() => projects || [], [projects]);
  const owners = useMemo(() => [...new Set(list.map((p) => ownerOf(p.repo.full_name)))].sort(), [list]);
  const languages = useMemo(() => [...new Set(list.map((p) => p.repo.language).filter(Boolean))].sort(), [list]);

  const visible = list.filter(({ repo }) => {
    if (visibility !== "all" && (visibility === "private") !== repo.private) return false;
    if (owner !== "all" && ownerOf(repo.full_name) !== owner) return false;
    if (language !== "all" && repo.language !== language) return false;
    const q = query.trim().toLowerCase();
    return !q || repo.full_name.toLowerCase().includes(q) || (repo.description || "").toLowerCase().includes(q);
  });

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <SearchInput value={query} onChange={setQuery} placeholder="Search repositories" label="Search repositories" className="w-full sm:w-64" />
        <Select label="Visibility" value={visibility} onChange={setVisibility} className="w-32"
          options={[{ value: "all", label: "All" }, { value: "public", label: "Public" }, { value: "private", label: "Private" }]} />
        <Select label="Owner" value={owner} onChange={setOwner} className="w-40"
          options={[{ value: "all", label: "All owners" }, ...owners.map((o) => ({ value: o, label: o }))]} />
        <Select label="Language" value={language} onChange={setLanguage} className="w-40"
          options={[{ value: "all", label: "All languages" }, ...languages.map((l) => ({ value: l, label: l }))]} />
        <Button variant="secondary" size="sm" className="ml-auto" onClick={reload} disabled={loading}>
          <RefreshCw size={14} className={loading ? "animate-spin" : ""} aria-hidden="true" /> Refresh
        </Button>
      </div>

      {error ? (
        <ErrorState title="Could not load repositories" message={error.message} onRetry={reload} />
      ) : loading && list.length === 0 ? (
        <div className="space-y-3" aria-busy="true">{[0, 1, 2].map((i) => <Skeleton key={i} className="h-20" />)}</div>
      ) : list.length === 0 ? (
        <EmptyState icon={FolderGit2} title="No accessible repositories">
          Install the PatchProof GitHub App and grant it access to at least one repository.
        </EmptyState>
      ) : visible.length === 0 ? (
        <EmptyState icon={FolderGit2} title="No repositories match">Try clearing the search or a filter.</EmptyState>
      ) : (
        <ul className="space-y-2" role="radiogroup" aria-label="Repositories">
          {visible.map((p) => {
            const { repo } = p;
            const selected = selectedId === p.id;
            return (
              <li key={p.id}>
                <div
                  className={`flex items-center gap-4 rounded-lg border bg-surface p-4 transition-colors ${
                    selected ? "border-brand" : "border-line hover:border-line-strong"
                  }`}
                >
                  <button
                    type="button"
                    role="radio"
                    aria-checked={selected}
                    disabled={p.connected}
                    onClick={() => onSelect(p.id)}
                    className="flex min-w-0 flex-1 items-center gap-4 text-left disabled:cursor-default"
                  >
                    <span className="shrink-0 text-muted">
                      {selected ? <CheckCircle2 size={20} className="text-brand" aria-hidden="true" /> : <Circle size={20} aria-hidden="true" />}
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="block truncate font-medium">{repo.full_name}</span>
                      <span className="block truncate text-sm text-muted">{repo.description || "No description provided."}</span>
                      <span className="mt-1.5 flex flex-wrap items-center gap-x-4 text-xs text-muted">
                        <span className="inline-flex items-center gap-1.5">{repo.private ? <Lock size={12} /> : <Globe size={12} />}{repo.private ? "Private" : "Public"}</span>
                        {repo.language && <span className="inline-flex items-center gap-1.5"><Code2 size={12} />{repo.language}</span>}
                        {repo.default_branch && <span className="inline-flex items-center gap-1.5"><GitBranch size={12} />{repo.default_branch}</span>}
                      </span>
                    </span>
                  </button>
                  {p.connected && (
                    <div className="flex shrink-0 items-center gap-3">
                      <IndexStatusBadge state={p.status.state} />
                      <LinkButton to={`/projects/${p.id}`} variant="secondary" size="sm">Open Existing Project</LinkButton>
                    </div>
                  )}
                </div>
              </li>
            );
          })}
        </ul>
      )}
      <p className="text-xs text-subtle">The last-updated date is not returned by the backend yet, so it is not shown here.</p>
      <div className="flex justify-end">
        <Button variant="primary" onClick={onNext} disabled={!selectedId}>Continue</Button>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ step 3 */

const PLANNED_SETTINGS = [
  "Automatic pull request review", "Enabled review agents", "Review severity threshold",
  "Automatic test verification", "Publish review comments to GitHub",
];

function ReadOnly({ label, children }) {
  return (
    <div>
      <dt className="text-xs uppercase tracking-wider text-subtle">{label}</dt>
      <dd className="mt-1 break-words text-sm">{children || <span className="text-subtle">Not provided</span>}</dd>
    </div>
  );
}

function StepConfigure({ project, onBack, onNext }) {
  const { repo } = project;
  return (
    <div className="space-y-5">
      <div className="rounded-lg border border-line bg-surface p-5">
        <dl className="grid gap-5 sm:grid-cols-2">
          <ReadOnly label="Project name">{repo.name}</ReadOnly>
          <ReadOnly label="Repository owner">{ownerOf(repo.full_name)}</ReadOnly>
          <ReadOnly label="Repository URL"><span className="font-mono text-[13px]">{repo.html_url}</span></ReadOnly>
          <ReadOnly label="Default branch"><span className="font-mono text-[13px]">{repo.default_branch}</span></ReadOnly>
          <div className="sm:col-span-2"><ReadOnly label="Description">{repo.description}</ReadOnly></div>
        </dl>
        <p className="mt-4 text-xs text-subtle">
          Name and description come from the GitHub repository. Custom project names are planned.
        </p>
      </div>

      <div className="rounded-lg border border-line bg-surface p-5">
        <h3 className="text-sm font-medium">Review settings</h3>
        <ul className="mt-3 divide-y divide-line">
          {PLANNED_SETTINGS.map((s) => (
            <li key={s} className="flex items-center justify-between py-2.5 text-sm text-muted">
              <label className="flex items-center gap-3"><input type="checkbox" disabled /> {s}</label>
              <StatusBadge tone="neutral">Planned</StatusBadge>
            </li>
          ))}
        </ul>
      </div>

      <div className="flex justify-between">
        <Button variant="ghost" onClick={onBack}>Back</Button>
        <Button variant="primary" onClick={onNext}>Continue</Button>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ step 4 */

function Stage({ state, label, detail }) {
  const icon = {
    done: <CheckCircle2 size={18} className="text-success" aria-hidden="true" />,
    active: <Loader2 size={18} className="animate-spin text-info" aria-hidden="true" />,
    failed: <XCircle size={18} className="text-danger" aria-hidden="true" />,
    pending: <Circle size={18} className="text-subtle" aria-hidden="true" />,
  }[state];
  const word = { done: "Done", active: "In progress", failed: "Failed", pending: "Waiting" }[state];
  return (
    <li className="flex items-start gap-3 py-3">
      <span className="mt-0.5">{icon}</span>
      <div className="min-w-0 flex-1">
        <div className={`text-sm ${state === "pending" ? "text-subtle" : "font-medium"}`}>{label}</div>
        {detail && <div className="break-words text-xs text-muted">{detail}</div>}
      </div>
      <span className="text-xs text-subtle">{word}</span>
    </li>
  );
}

/** Which stage failed, judged from the backend's own error text. */
const cloneFailed = (status) => /clone\/update failed/i.test(status?.last_scan?.error || "");

function stagesFor(phase, status) {
  const state = status?.state;
  const accepted = phase !== "idle" && phase !== "starting" && phase !== "request-failed";
  const failed = state === "FAILED";
  const ready = state === "READY";

  const prepare = ready || state === "SCANNING" ? "done"
    : failed ? (cloneFailed(status) ? "failed" : "done")
    : accepted ? "active" : "pending";
  const scan = ready ? "done"
    : failed ? (cloneFailed(status) ? "pending" : "failed")
    : state === "SCANNING" ? "active" : "pending";

  return [
    { label: "Repository connection established", state: accepted ? "done" : phase === "starting" ? "active" : "pending" },
    { label: "Cloning repository and creating the MAIN snapshot", state: prepare },
    { label: "Parsing source files and storing repository knowledge", state: scan,
      detail: state === "SCANNING" ? "Files, symbols, imports and calls are being extracted." : undefined },
    { label: "Repository ready", state: ready ? "done" : "pending" },
  ];
}

function StepInitialize({ project, onBack, onFinished }) {
  const [phase, setPhase] = useState("idle");    // idle | starting | polling | done | failed | legacy | request-failed
  const [status, setStatus] = useState(null);
  const [error, setError] = useState(null);
  const [pollWarning, setPollWarning] = useState(null);
  const [slow, setSlow] = useState(false);
  const finished = useRef(onFinished);
  useEffect(() => { finished.current = onFinished; });

  const start = async () => {
    setPhase("starting");
    setError(null);
    setPollWarning(null);
    try {
      const res = await cloneRepository(project.id);
      setStatus(res.status || null);
      setPhase(res.status ? "polling" : "legacy");
      if (!res.status) finished.current(null);
    } catch (err) {
      setError(err.message);
      setPhase("request-failed");
    }
  };

  useEffect(() => {
    if (phase !== "polling") return undefined;
    const controller = new AbortController();
    let timer;

    const tick = async () => {
      try {
        const s = await getRepositoryStatus(project.id, controller.signal);
        setStatus(s);
        setPollWarning(null);
        if (s.state === "READY") { setPhase("done"); finished.current(s); return; }
        if (s.state === "FAILED") { setPhase("failed"); return; }
      } catch (err) {
        if (err.name === "AbortError") return;
        if (err.status === 404) { setPhase("legacy"); finished.current(null); return; }
        setPollWarning(err.message);       // transient: keep trying
      }
      timer = setTimeout(tick, 2000);
    };
    timer = setTimeout(tick, 800);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [phase, project.id]);

  const running = phase === "starting" || phase === "polling";

  // After five minutes of waiting, say so (computed in an effect, not during render).
  useEffect(() => {
    if (!running) return undefined;
    const t = setTimeout(() => setSlow(true), 5 * 60_000);
    return () => { clearTimeout(t); setSlow(false); };
  }, [running]);

  return (
    <div className="space-y-5">
      <div className="rounded-lg border border-line bg-surface p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="min-w-0">
            <div className="truncate font-medium">{project.repo.full_name}</div>
            <div className="text-sm text-muted">
              {phase === "idle" ? "Ready to start. This clones the repository and builds its knowledge base." : "Onboarding"}
            </div>
          </div>
          {phase === "idle" && <Button variant="primary" onClick={start}>Start onboarding</Button>}
          {running && <StatusBadge tone="info" icon={Loader2} spinning>Working</StatusBadge>}
          {phase === "done" && <StatusBadge tone="success">Ready</StatusBadge>}
          {phase === "failed" && <StatusBadge tone="danger">Failed</StatusBadge>}
        </div>

        {phase !== "idle" && phase !== "legacy" && phase !== "request-failed" && (
          <ul className="mt-4 divide-y divide-line border-t border-line" aria-live="polite">
            {stagesFor(phase, status).map((s) => <Stage key={s.label} {...s} />)}
          </ul>
        )}
      </div>

      {phase === "request-failed" && (
        <ErrorState title="Could not start onboarding" message={error} onRetry={start} />
      )}
      {phase === "failed" && (
        <ErrorState
          title="Onboarding failed"
          message={status?.last_scan?.error || "The backend reported a failure without details."}
          onRetry={start}
        />
      )}
      {phase === "legacy" && (
        <Notice tone="warning" icon={Info} title="Repository cloned — indexing not yet available">
          The backend accepted the clone request but does not report indexing status, so PatchProof cannot confirm
          the knowledge base was built. Nothing further is claimed here.
        </Notice>
      )}
      {pollWarning && running && (
        <Notice tone="warning" icon={AlertCircle} title="Status check failed">Still trying: {pollWarning}</Notice>
      )}
      {slow && (
        <Notice tone="neutral" icon={Info} title="This is taking longer than usual">
          Large repositories can take a while. You can leave this page; processing continues on the server and the
          project page shows its status.
        </Notice>
      )}
      <p className="text-xs text-subtle">
        Finer steps (file discovery, symbol extraction) are not reported by the backend, so no percentage is shown.
      </p>

      <div className="flex justify-between">
        <Button variant="ghost" onClick={onBack} disabled={running}>Back</Button>
        {(phase === "done" || phase === "legacy") && (
          <Button variant="primary" onClick={() => onFinished(status, true)}>Continue</Button>
        )}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ step 5 */

function Fact({ label, value, hint }) {
  const missing = value === undefined || value === null || value === "";
  return (
    <div className="rounded-lg border border-line bg-surface p-4">
      <div className="text-xs text-muted">{label}</div>
      <div className="mt-1.5">
        {missing ? <span className="text-sm text-subtle">Not reported</span> : <span className="text-lg font-semibold tabular-nums">{value}</span>}
      </div>
      {hint && <div className="mt-1 text-xs text-subtle">{hint}</div>}
    </div>
  );
}

function StepComplete({ project, status }) {
  const scan = status?.last_scan;
  const duration = durationBetween(scan?.started_at, scan?.completed_at);
  return (
    <div className="space-y-5">
      <div className="rounded-lg border border-line bg-surface p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="font-medium">{project.repo.full_name}</div>
            <div className="text-sm text-muted">
              {status ? "Onboarding finished" : "Cloned; indexing status unavailable from this backend"}
            </div>
          </div>
          <IndexStatusBadge state={status?.state ?? "NOT_STARTED"} />
        </div>
      </div>

      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        <Fact label="Indexed commit" value={status?.commit_sha ? shortSha(status.commit_sha) : null} />
        <Fact label="Files discovered" value={status?.counts ? nf.format(status.counts.files) : null} />
        <Fact label="Symbols extracted" value={status?.counts ? nf.format(status.counts.symbols) : null} />
        <Fact label="References extracted" value={null} hint="Not reported by the backend yet" />
        <Fact label="Detected languages" value={null} hint={project.repo.language ? `GitHub primary language: ${project.repo.language}` : undefined} />
        <Fact label="Scan duration" value={duration} />
      </div>

      {scan?.files_failed > 0 && (
        <Notice tone="warning" icon={AlertCircle} title={`${scan.files_failed} file(s) could not be parsed`}>
          {scan.error}
        </Notice>
      )}

      <div className="flex justify-end gap-3">
        <LinkButton to="/projects" variant="secondary">All projects</LinkButton>
        <LinkButton to={`/projects/${project.id}`} variant="primary">Open Project</LinkButton>
      </div>
    </div>
  );
}

/* ----------------------------------------------------------------- wizard */

export default function NewProject() {
  const { user } = useAuth();
  const { data: projects, error, loading, reload } = useAsync((signal) => listProjects(signal), []);
  const [step, setStep] = useState(1);
  const [selectedId, setSelectedId] = useState(null);
  const [finalStatus, setFinalStatus] = useState(undefined);

  const selected = projects?.find((p) => p.id === selectedId);

  // Each step starts at the top of the page.
  useEffect(() => { window.scrollTo({ top: 0 }); }, [step]);

  const onFinished = (status, advance = false) => {
    setFinalStatus(status);
    if (advance) setStep(5);
  };

  return (
    <div className="mx-auto max-w-3xl space-y-8">
      <header>
        <h1 className="text-2xl font-semibold tracking-tight">Create New Project</h1>
        <p className="mt-1 text-sm text-muted">
          Connect a repository. PatchProof will clone it, scan it, and store its structure.
        </p>
      </header>

      <Stepper step={step} />

      {step === 1 && (
        <StepConnect user={user} projects={projects} error={error} loading={loading} onNext={() => setStep(2)} />
      )}
      {step === 2 && (
        <StepSelect
          projects={projects} error={error} loading={loading} reload={reload}
          selectedId={selectedId} onSelect={setSelectedId} onNext={() => setStep(3)}
        />
      )}
      {step === 3 && selected && (
        <StepConfigure project={selected} onBack={() => setStep(2)} onNext={() => setStep(4)} />
      )}
      {step === 4 && selected && (
        <StepInitialize project={selected} onBack={() => setStep(3)} onFinished={onFinished} />
      )}
      {step === 5 && selected && <StepComplete project={selected} status={finalStatus ?? null} />}

      {step > 1 && step < 5 && (
        <p className="text-center text-xs text-subtle">
          Not what you wanted? <Link to="/projects" className="underline-offset-4 hover:underline">Back to projects</Link>
        </p>
      )}
    </div>
  );
}
