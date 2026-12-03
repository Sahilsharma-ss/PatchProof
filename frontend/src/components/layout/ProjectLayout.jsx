import { createContext, useContext, useEffect } from "react";
import { Outlet, useParams } from "react-router-dom";
import { FolderGit2 } from "lucide-react";

import { useQueryClient } from "@tanstack/react-query";

import { generationOf } from "../../hooks/generation";
import { useAsync } from "../../hooks/useAsync";
import { getProject } from "../../services/projectService";
import { LinkButton } from "../common/Button";
import { EmptyState, ErrorState, Skeleton } from "../common/feedback";
import { useCrumbLabel } from "./AppLayout";

const ProjectContext = createContext(null);

/** { project, reload } for any page under /projects/:projectId. */
// eslint-disable-next-line react-refresh/only-export-components
export function useProject() {
  const ctx = useContext(ProjectContext);
  if (!ctx) throw new Error("useProject must be used inside ProjectLayout");
  return ctx;
}

export function ProjectLayout() {
  const { projectId } = useParams();
  const { data: project, error, loading, reload } = useAsync(
    (signal) => getProject(projectId, signal),
    [projectId],
  );

  useCrumbLabel(projectId, project?.repo?.full_name);

  // A new indexed snapshot makes every cached answer about the old one obsolete: drop them.
  const client = useQueryClient();
  const generation = generationOf(project?.status);
  useEffect(() => {
    client.removeQueries({
      predicate: (q) => q.queryKey[0] === "retrieval" && q.queryKey[1] === String(projectId) && q.queryKey[2] !== generation,
    });
  }, [client, projectId, generation]);

  // While the backend is cloning or scanning, every project page stays current.
  const state = project?.status?.state;
  const working = state === "PREPARING" || state === "SCANNING";
  useEffect(() => {
    if (!working) return undefined;
    const timer = setInterval(reload, 3000);
    return () => clearInterval(timer);
  }, [working, reload]);

  if (loading && !project) {
    return (
      <div className="space-y-4" aria-busy="true" aria-label="Loading project">
        <Skeleton className="h-9 w-72" />
        <Skeleton className="h-4 w-96" />
        <div className="grid gap-3 pt-4 sm:grid-cols-2 lg:grid-cols-4">
          {[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-24" />)}
        </div>
      </div>
    );
  }

  if (error) {
    return <ErrorState title="Could not load this project" message={error.message} onRetry={reload} />;
  }

  if (!project) {
    return (
      <EmptyState
        icon={FolderGit2}
        title="Repository not found"
        action={<LinkButton to="/projects" variant="secondary">Back to projects</LinkButton>}
      >
        This repository is not available through your PatchProof GitHub App installation.
      </EmptyState>
    );
  }

  if (!project.connected) {
    return (
      <EmptyState
        icon={FolderGit2}
        title="This repository is not connected yet"
        action={<LinkButton to="/projects/new" variant="primary">Connect a repository</LinkButton>}
      >
        {project.repo.full_name} is available to PatchProof but has not been cloned and indexed.
      </EmptyState>
    );
  }

  return (
    <ProjectContext.Provider value={{ project, reload }}>
      <Outlet />
    </ProjectContext.Provider>
  );
}
