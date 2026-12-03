import { PlannedSection } from "../../components/common/PlannedPage";
import { useProject } from "../../components/layout/ProjectLayout";
import { SnapshotCard } from "../../components/projects/SnapshotCard";

export default function ProjectVersions() {
  const { project } = useProject();

  return (
    <div className="space-y-6">
      <header>
        <h1 className="text-2xl font-semibold tracking-tight">Versions</h1>
        <p className="mt-1 max-w-2xl text-sm text-muted">
          The history of what PatchProof knows about this repository: the trusted MAIN snapshot, temporary
          pull request overlays, and merged changes.
        </p>
      </header>

      <SnapshotCard project={project} />

      <PlannedSection
        title="Repository version history"
        needs={["GET /api/projects/{id}/versions"]}
      >
        Indexed commits with their message, branch, author, indexing time, scan and snapshot status.
        Today only the current indexed commit is known.
      </PlannedSection>

      <PlannedSection
        title="Pull request overlays"
        needs={["GET /api/projects/{id}/snapshots"]}
      >
        Each open pull request gets a temporary overlay holding only its changed files (added, modified, deleted,
        renamed). The database can store overlays, but nothing creates them from real pull requests yet.
      </PlannedSection>

      <PlannedSection
        title="Merged pull request history"
        needs={["GET /api/projects/{id}/pull-requests?state=merged"]}
      >
        Merged pull requests with their merge commit, review reports, and whether the MAIN snapshot has been
        updated. A completed review never updates MAIN by itself.
      </PlannedSection>
    </div>
  );
}
