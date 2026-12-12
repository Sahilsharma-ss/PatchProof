import { GitPullRequest } from "lucide-react";
import { Link } from "react-router-dom";

import { LayerBadge } from "../../components/pullRequests/PrSections";
import { QueryState } from "../../components/retrieval/QueryState";
import { usePullRequests } from "../../hooks/pullRequests";
import { fullDate, shortSha, timeAgo } from "../../utils/format";

const th = "px-3 py-2 text-left text-xs font-medium text-muted";
const td = "px-3 py-2";

export default function PullRequests() {
  const q = usePullRequests();
  return (
    <div className="space-y-6">
      <header>
        <h1 className="text-2xl font-semibold tracking-tight">Pull Requests</h1>
        <p className="mt-1 max-w-2xl text-sm text-muted">
          Open pull requests into the tracked branch that PatchProof has analysed. A pull request appears here when GitHub reports it
          and a worker has analysed what it changes. The list refreshes on its own.
        </p>
      </header>

      <QueryState query={q} rows={3} isEmpty={(body) => !body.data?.length}
        empty={{ icon: GitPullRequest, title: "No pull requests yet",
          children: "Open a pull request into the tracked branch on GitHub. It shows up here once its analysis has been queued." }}>
        {(body) => (
          <div className="overflow-x-auto rounded-md border border-line">
            <table className="w-full text-sm">
              <thead className="bg-surface-2"><tr>
                <th className={th}>Pull request</th><th className={th}>State</th><th className={th}>Head commit</th><th className={th}>Last analysis</th>
              </tr></thead>
              <tbody className="divide-y divide-line">
                {body.data.map((p) => (
                  <tr key={p.pr_number}>
                    <td className={td}><Link to={String(p.pr_number)} className="font-medium text-brand hover:underline">#{p.pr_number}</Link></td>
                    <td className={td}>
                      <LayerBadge state={p.state} />
                      {p.sync_pending && <span className="ml-2 text-xs text-muted">update queued</span>}
                    </td>
                    <td className={`${td} font-mono text-xs`} title={p.head_sha || ""}>{shortSha(p.head_sha) || "—"}</td>
                    <td className={td}>{p.built_at ? <span title={fullDate(p.built_at)}>{timeAgo(p.built_at)}</span> : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </QueryState>
    </div>
  );
}
