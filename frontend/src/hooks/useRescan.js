import { useCallback, useState } from "react";

import { cloneRepository } from "../services/repositoryService";

/**
 * "Refresh and rescan": the existing clone endpoint updates the clone from GitHub and rescans
 * (only changed files are rewritten). Shared by every page that offers the action.
 *   const { busy, error, run } = useRescan(project.id, reload);
 */
export function useRescan(projectId, onStarted) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  const run = useCallback(async () => {
    setBusy(true);
    setError(null);
    try {
      await cloneRepository(projectId);
      onStarted?.();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }, [projectId, onStarted]);

  return { busy, error, run };
}
