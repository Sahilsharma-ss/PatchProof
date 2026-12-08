import {
  Bot, Boxes, FlaskConical, GitPullRequest, Network, Play, ScanLine, ShieldCheck, Terminal, TriangleAlert,
  XCircle, Workflow, FileSearch, ListChecks, Database, Radar, Code2,
} from "lucide-react";

import { ExampleReview } from "../../components/landing/ExampleReview";
import { LinkButton } from "../../components/common/Button";
import { StatusBadge } from "../../components/common/StatusBadge";
import { useAuth } from "../../context/AuthContext";

const PROBLEMS = [
  { icon: FileSearch, title: "A diff without context", text: "Reviewers see changed lines, not the rest of the repository those lines depend on." },
  { icon: Network, title: "Indirect dependencies are missed", text: "A change in one function can break callers several files away." },
  { icon: Bot, title: "AI false positives", text: "Generated review comments sound confident whether or not they are correct." },
  { icon: TriangleAlert, title: "Unverified suggestions", text: "A suggestion nobody ran is an opinion, not evidence." },
  { icon: XCircle, title: "Regressions tests do not catch", text: "Existing tests only cover behavior someone thought to test before." },
];

const FEATURES = [
  { icon: Database, title: "Repository Intelligence", text: "Understand files, symbols, imports and dependencies across the whole repository." },
  { icon: Radar, title: "Pull Request Impact Analysis", text: "Identify which components a change may affect, beyond the lines it touches." },
  { icon: Bot, title: "Specialized AI Agents", text: "Security, logic and regression analysis, each focused on one kind of problem.", tone: "ai" },
  { icon: FlaskConical, title: "Automated Test Generation", text: "Turn a suspected bug into a testable hypothesis with a concrete test." },
  { icon: Boxes, title: "Isolated Verification", text: "Run tests in a controlled environment, on the base commit and on the pull request." },
  { icon: ListChecks, title: "Evidence-Based Reports", text: "Every finding is shown next to the evidence that supports or fails to support it." },
];

const STEPS = [
  { icon: GitPullRequest, title: "Connect repository", text: "Authorize PatchProof through the GitHub App for the repositories you choose." },
  { icon: Database, title: "Build knowledge base", text: "Parse the repository into files, symbols, imports and calls." },
  { icon: ScanLine, title: "Analyze pull request", text: "Overlay the change on the knowledge base and find what it affects." },
  { icon: Workflow, title: "Generate hypotheses", text: "Agents propose specific, checkable claims about possible bugs." },
  { icon: Terminal, title: "Execute tests", text: "Run generated tests against the base and the proposed code." },
  { icon: ShieldCheck, title: "Evidence-based report", text: "Findings are classified by what the test results actually show." },
];

const LANGUAGES = ["Python", "JavaScript", "TypeScript", "Java"];

function Section({ id, title, intro, children }) {
  return (
    <section id={id} className="scroll-mt-20 border-t border-line py-16 sm:py-20">
      <div className="mx-auto max-w-6xl px-4 sm:px-6">
        <h2 className="text-2xl font-semibold tracking-tight">{title}</h2>
        {intro && <p className="mt-2 max-w-2xl text-muted">{intro}</p>}
        <div className="mt-10">{children}</div>
      </div>
    </section>
  );
}

export default function Landing() {
  const { status } = useAuth();
  const signedIn = status === "authenticated";

  return (
    <div className="page-enter">
      <section className="mx-auto max-w-6xl px-4 pb-16 pt-14 sm:px-6 sm:pb-24 sm:pt-20">
        <div className="grid items-center gap-12 lg:grid-cols-[1.05fr_1fr]">
          <div>
            <StatusBadge tone="ai" icon={Code2}>Repository-aware pull request review</StatusBadge>
            <h1 className="mt-5 text-4xl font-semibold leading-[1.1] tracking-tight sm:text-5xl">
              Don't just review code. <span className="text-brand">Verify it.</span>
            </h1>
            <p className="mt-5 max-w-xl text-[17px] leading-relaxed text-muted">
              PatchProof understands your repository, analyzes pull requests, identifies potential issues,
              and attempts to verify them through actual test execution before presenting findings.
            </p>
            <div className="mt-8 flex flex-wrap gap-3">
              {signedIn ? (
                <>
                  <LinkButton to="/dashboard" variant="primary" size="lg">Open Dashboard</LinkButton>
                  <LinkButton to="/projects/new" variant="secondary" size="lg">Create Project</LinkButton>
                </>
              ) : (
                <>
                  <LinkButton to="/login" variant="primary" size="lg">Get Started</LinkButton>
                  <a href="#how-it-works" className="inline-flex h-11 items-center justify-center gap-2 rounded-md border border-line-strong bg-surface px-6 text-[15px] font-medium transition-colors hover:bg-surface-2">
                    <Play size={14} aria-hidden="true" /> Explore How It Works
                  </a>
                </>
              )}
            </div>
            <p className="mt-4 text-xs text-subtle">
              Repository indexing is available now. Pull request review and test verification are in development.
            </p>
          </div>

          <ExampleReview variant="hero" />
        </div>
      </section>

      <Section
        title="Reviewing a diff is not enough"
        intro="Conventional review, human or AI, tends to stop at the lines that changed."
      >
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {PROBLEMS.map(({ icon: Icon, title, text }) => (
            <div key={title} className="rounded-lg border border-line bg-surface p-5">
              <Icon size={18} className="text-muted" aria-hidden="true" />
              <h3 className="mt-3 font-medium">{title}</h3>
              <p className="mt-1.5 text-sm text-muted">{text}</p>
            </div>
          ))}
        </div>
      </Section>

      <Section id="features" title="What PatchProof does" intro="From understanding a repository to presenting evidence.">
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {FEATURES.map(({ icon: Icon, title, text, tone }) => (
            <div key={title} className="rounded-lg border border-line bg-surface p-5 transition-colors hover:border-line-strong">
              <span className={`flex h-9 w-9 items-center justify-center rounded-md ${tone === "ai" ? "bg-ai-soft text-ai" : "bg-surface-2 text-fg"}`}>
                <Icon size={18} aria-hidden="true" />
              </span>
              <h3 className="mt-4 font-medium">{title}</h3>
              <p className="mt-1.5 text-sm text-muted">{text}</p>
            </div>
          ))}
        </div>
      </Section>

      <Section id="how-it-works" title="How PatchProof works" intro="Six stages, each one feeding the next.">
        <ol className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {STEPS.map(({ icon: Icon, title, text }, i) => (
            <li key={title} className="relative rounded-lg border border-line bg-surface p-5">
              <div className="flex items-center gap-3">
                <span className="flex h-7 w-7 items-center justify-center rounded-full bg-surface-2 text-xs font-medium text-muted">{i + 1}</span>
                <Icon size={17} className="text-muted" aria-hidden="true" />
              </div>
              <h3 className="mt-3 font-medium">{title}</h3>
              <p className="mt-1.5 text-sm text-muted">{text}</p>
            </li>
          ))}
        </ol>
      </Section>

      <Section id="example" title="An example review" intro="This is an illustration of the intended report format. It is not a real review of a real repository.">
        <div className="mx-auto max-w-3xl">
          <ExampleReview variant="full" />
        </div>
      </Section>

      <Section title="Supported languages" intro="Parser support and automated verification are separate capabilities.">
        <div className="grid gap-4 lg:grid-cols-2">
          <div className="rounded-lg border border-line bg-surface p-5">
            <div className="flex items-center justify-between">
              <h3 className="font-medium">Repository parsing</h3>
              <StatusBadge tone="success">Targeted</StatusBadge>
            </div>
            <ul className="mt-4 flex flex-wrap gap-2">
              {LANGUAGES.map((l) => (
                <li key={l} className="rounded-md border border-line bg-surface-2 px-3 py-1 font-mono text-[13px]">{l}</li>
              ))}
            </ul>
          </div>
          <div className="rounded-lg border border-line bg-surface p-5">
            <div className="flex items-center justify-between">
              <h3 className="font-medium">Automated verification</h3>
              <StatusBadge tone="neutral">Planned</StatusBadge>
            </div>
            <p className="mt-4 text-sm text-muted">
              Test generation and sandboxed execution are in development and are not available yet.
              Supported languages for verification will be announced when they are.
            </p>
          </div>
        </div>
      </Section>

      <section className="border-t border-line py-16">
        <div className="mx-auto max-w-6xl px-4 text-center sm:px-6">
          <h2 className="text-2xl font-semibold tracking-tight">Start with your repository</h2>
          <p className="mx-auto mt-2 max-w-lg text-muted">Connect a repository and build its knowledge base.</p>
          <div className="mt-6">
            <LinkButton to={signedIn ? "/projects/new" : "/login"} variant="primary" size="lg">
              {signedIn ? "Create Project" : "Get Started"}
            </LinkButton>
          </div>
        </div>
      </section>
    </div>
  );
}
