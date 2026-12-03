import { QueryClient } from "@tanstack/react-query";

/**
 * One cache for retrieval data. Keys always start with ["retrieval", repositoryId, snapshotGeneration, ...]
 * (see hooks/retrieval.js), so data of one repository or one indexed commit is never reused for another.
 * 4xx answers are final (not retried); network failures are retried once by the API client itself.
 */
export function createQueryClient() {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 60_000,
        gcTime: 5 * 60_000,
        refetchOnWindowFocus: false,
        retry: false,
      },
    },
  });
}

export const queryClient = createQueryClient();
