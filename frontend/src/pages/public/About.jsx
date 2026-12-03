import { LinkButton } from "../../components/common/Button";
import { StatusBadge } from "../../components/common/StatusBadge";

const STATUS = [
  { name: "GitHub sign-in and GitHub App access", state: "Available", tone: "success" },
  { name: "Repository selection, cloning and parsing into the knowledge base", state: "Available", tone: "success" },
  { name: "Reference resolution (calls and imports linked to definitions)", state: "In development", tone: "info" },
  { name: "Pull request overlay and impact analysis", state: "In development", tone: "info" },
  { name: "AI review agents, test generation, sandboxed verification", state: "Planned", tone: "neutral" },
];

export default function About() {
  return (
    <div className="page-enter mx-auto max-w-3xl px-4 py-16 sm:px-6">
      <h1 className="text-3xl font-semibold tracking-tight">About PatchProof</h1>
      <p className="mt-4 text-[17px] leading-relaxed text-muted">
        PatchProof is a repository-aware pull request reviewer built around one idea: a review comment is
        only useful if there is evidence behind it. Instead of reading a diff in isolation, PatchProof builds
        a structural understanding of the whole repository, works out what a change can affect, and tries to
        confirm suspected problems by running tests before it reports them.
      </p>

      <h2 className="mt-12 text-xl font-semibold tracking-tight">What it is not</h2>
      <p className="mt-3 leading-relaxed text-muted">
        It is not a chatbot, and it does not claim a change is safe because an AI read it. A failing generated
        test is treated as evidence to interpret, not as proof of a bug, and results are always reported next to
        what was actually run.
      </p>

      <h2 className="mt-12 text-xl font-semibold tracking-tight">Where the project stands</h2>
      <ul className="mt-4 divide-y divide-line rounded-lg border border-line bg-surface">
        {STATUS.map((s) => (
          <li key={s.name} className="flex items-center justify-between gap-4 px-4 py-3 text-sm">
            <span>{s.name}</span>
            <StatusBadge tone={s.tone}>{s.state}</StatusBadge>
          </li>
        ))}
      </ul>

      <div className="mt-10 flex gap-3">
        <LinkButton to="/docs" variant="secondary">Read the documentation</LinkButton>
        <LinkButton to="/login" variant="primary">Get Started</LinkButton>
      </div>
    </div>
  );
}
