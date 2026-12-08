import { FileCode, GitPullRequest } from "lucide-react";

import { StatusBadge } from "../common/StatusBadge";

// ILLUSTRATIVE DATA. This is an example of what a PatchProof review is meant to look like.
// It is not produced by the product and must stay labelled as an example.

const CODE = [
  { n: 12, kind: "ctx", text: "def apply_discount(price, pct):" },
  { n: 13, kind: "del", text: "    pct = min(max(pct, 0), 100)" },
  { n: 14, kind: "ctx", text: "    return price * (1 - pct / 100)" },
];

const kindClass = {
  ctx: "text-muted",
  del: "bg-danger-soft text-danger",
  add: "bg-success-soft text-success",
};

function DemoLabel() {
  return (
    <span className="rounded-full border border-line-strong px-2 py-0.5 text-[11px] uppercase tracking-wide text-muted">
      Example · demo data
    </span>
  );
}

function TestBox({ title, sha, tone, result, time }) {
  return (
    <div className="rounded-md border border-line bg-surface-2 p-3">
      <div className="flex items-center justify-between text-xs text-muted">
        <span>{title}</span>
        <span className="font-mono">{sha}</span>
      </div>
      <div className="mt-2 flex items-center justify-between">
        <StatusBadge tone={tone}>{result}</StatusBadge>
        <span className="font-mono text-xs text-subtle">{time}</span>
      </div>
    </div>
  );
}

export function ExampleReview({ variant = "full" }) {
  const full = variant === "full";

  return (
    <div className="overflow-hidden rounded-xl border border-line bg-surface shadow-sm" aria-label="Example review (illustrative)">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-4 py-3">
        <div className="flex min-w-0 items-center gap-2 text-sm">
          <GitPullRequest size={16} className="shrink-0 text-muted" aria-hidden="true" />
          <span className="font-medium">PR #42</span>
          <span className="truncate text-muted">Apply promo discount at checkout</span>
        </div>
        <DemoLabel />
      </div>

      <div className="space-y-4 p-4">
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="text-sm font-medium">Missing discount validation</h3>
          <StatusBadge tone="danger">High</StatusBadge>
          <StatusBadge tone="success">Verified</StatusBadge>
        </div>

        <div className="grid grid-cols-2 gap-3">
          <TestBox title="Baseline" sha="a1b2c3d" tone="success" result="Passed" time="0.04s" />
          <TestBox title="Pull request" sha="e4f5a6b" tone="danger" result="Failed" time="0.05s" />
        </div>

        {full && (
          <>
            <div>
              <div className="mb-1.5 flex items-center gap-1.5 font-mono text-xs text-muted">
                <FileCode size={13} aria-hidden="true" /> services/pricing.py
              </div>
              <pre className="overflow-x-auto rounded-md border border-line bg-surface-2 py-2 font-mono text-[12.5px] leading-6">
                {CODE.map((l) => (
                  <div key={l.n} className={`flex px-3 ${kindClass[l.kind]}`}>
                    <span className="w-8 shrink-0 select-none text-subtle">{l.n}</span>
                    <span className="w-4 shrink-0 select-none">{l.kind === "del" ? "-" : " "}</span>
                    <code>{l.text}</code>
                  </div>
                ))}
              </pre>
            </div>

            <div>
              <div className="mb-1.5 text-xs font-medium uppercase tracking-wider text-subtle">Execution evidence</div>
              <pre className="overflow-x-auto rounded-md border border-line bg-surface-2 p-3 font-mono text-[12.5px] leading-6 text-muted">
{`test_discount_rejects_over_100
  baseline      a1b2c3d  PASSED
  pull request  e4f5a6b  FAILED
AssertionError: apply_discount(100, 150) returned -50.0
                expected ValueError for pct > 100`}
              </pre>
            </div>

            <div className="rounded-md border border-line p-3 text-sm">
              <div className="mb-1 text-xs font-medium uppercase tracking-wider text-subtle">Suggested remediation</div>
              <p className="text-muted">
                Restore the clamp on <code className="font-mono text-fg">pct</code> or raise{" "}
                <code className="font-mono text-fg">ValueError</code> when it is outside 0–100.
                Shown as a suggestion only; nothing is applied automatically.
              </p>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
