import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useState } from "react";

import { cloneRepository } from "../services/repositoryService";

/**
 * "Refresh and rescan": the existing clone endpoint updates the clone from GitHub and rescans
 * (only changed files are rewritten). Shared by every page that offers the action.
 *   const { busy, error, run } = useRescan(project.id, reload);
 */
export function useRescan(projectId, onStarted) {
  const client = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  const run = useCallback(async (options) => {
    const full = options?.full === true;      // `run` is also used as an onClick handler, whose argument is an event
    setBusy(true);
    setError(null);
    try {
      await cloneRepository(projectId, { full });
      // Cached answers describe the snapshot that is about to be replaced.
      await client.invalidateQueries({ queryKey: ["retrieval", String(projectId)] });
      onStarted?.();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }, [projectId, onStarted, client]);

  return { busy, error, run };
}
