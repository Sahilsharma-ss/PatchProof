import { LinkButton } from "../../components/common/Button";

const OUTCOMES = [
  ["Passes on the base, fails on the pull request", "Potential regression"],
  ["Fails on both", "Potential pre-existing issue"],
  ["Fails on the base, passes on the pull request", "Potential improvement"],
  ["Passes on both", "Suspected issue not reproduced"],
  ["The environment or a dependency broke", "Inconclusive"],
];

function Doc({ id, title, children }) {
  return (
    <section id={id} className="scroll-mt-20 border-t border-line py-8">
      <h2 className="text-xl font-semibold tracking-tight">{title}</h2>
      <div className="mt-3 space-y-3 leading-relaxed text-muted">{children}</div>
    </section>
  );
}

export default function Docs() {
  return (
    <div className="page-enter mx-auto max-w-3xl px-4 py-16 sm:px-6">
      <h1 className="text-3xl font-semibold tracking-tight">Documentation</h1>
      <p className="mt-3 text-muted">A short guide to the concepts and to what works today.</p>

      <div className="mt-8">
        <Doc id="getting-started" title="Getting started">
          <ol className="list-decimal space-y-2 pl-5">
            <li>Sign in with GitHub.</li>
            <li>Install the PatchProof GitHub App on your account and choose which repositories it may read.</li>
            <li>Choose <em>Create Project</em>, pick a repository and start onboarding.</li>
            <li>PatchProof clones the repository, parses it, and stores its structure. The project page shows the real status of each step.</li>
          </ol>
        </Doc>

        <Doc id="knowledge-base" title="Repository Knowledge Base">
          <p>
            The knowledge base is a structural model of your repository: files, functions, classes, parameters,
            variables, imports and calls. Source code itself is read from Git at a specific commit; it is not copied
            into the database.
          </p>
          <p>
            Calls and imports are first stored as extracted. A resolver then links each one to the definition it refers
            to, only when it can show evidence: otherwise the reference is kept as ambiguous, external, unresolved or
            pending. Python, JavaScript, TypeScript and Java have resolvers today; other languages stay pending until theirs exists.
          </p>
        </Doc>

        <Doc id="scans-vs-reviews" title="Scans and reviews are different">
          <p>A <strong className="text-fg">scan</strong> builds or updates the knowledge base for a commit.</p>
          <p>A <strong className="text-fg">review</strong> uses that knowledge to analyze a proposed change.</p>
          <p>A cloned repository is not necessarily an indexed one, and an indexed repository has not necessarily been reviewed.</p>
        </Doc>

        <Doc id="verification" title="How verification results are read">
          <div className="overflow-hidden rounded-lg border border-line">
            <table className="w-full text-left text-sm">
              <thead className="bg-surface-2 text-xs uppercase tracking-wider text-subtle">
                <tr><th className="px-4 py-2 font-medium">Test result</th><th className="px-4 py-2 font-medium">Reported as</th></tr>
              </thead>
              <tbody className="divide-y divide-line">
                {OUTCOMES.map(([a, b]) => (
                  <tr key={a}><td className="px-4 py-2.5">{a}</td><td className="px-4 py-2.5 text-fg">{b}</td></tr>
                ))}
              </tbody>
            </table>
          </div>
          <p>A failing generated test is never presented as proof of a bug on its own.</p>
        </Doc>
      </div>

      <div className="mt-6"><LinkButton to="/login" variant="primary">Get Started</LinkButton></div>
    </div>
  );
}
