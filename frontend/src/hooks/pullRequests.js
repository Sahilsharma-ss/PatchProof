import { keepPreviousData, useQuery } from "@tanstack/react-query";

import * as api from "../services/pullRequestService";
import { useScope } from "./retrieval";

/**
 * Pull request data hooks. Cache keys are ["pr", repositoryId, prNumber, headSha, <endpoint>, ...arguments].
 *
 * The layer's head commit is read first (`usePullRequestStatus`, which answers in every state). Every other request is
 * pinned to that head (`?head_sha=`) and keyed on it, so one page never mixes data from two heads: when the PR gets a
 * new commit, the status poll sees the new head and every section reloads for it.
 */
const POLL_MS = 10_000;

export function usePullRequests() {
  const { repoId } = useScope();
  return useQuery({
    queryKey: ["pr", repoId, "list"],
    queryFn: ({ signal }) => api.listPullRequests(repoId, { limit: 100 }, signal),
    refetchInterval: POLL_MS,
    placeholderData: keepPreviousData,
  });
}

export function usePullRequestStatus(prNumber) {
  const { repoId } = useScope();
  return useQuery({
    queryKey: ["pr", repoId, prNumber, "status"],
    queryFn: ({ signal }) => api.getPullRequestStatus(repoId, prNumber, signal),
    refetchInterval: POLL_MS,
  });
}

/**
 * What the author says the PR does (title, description, commits), read live from GitHub by the backend. Keyed on the layer's
 * head so a new commit refetches it; otherwise cached for a minute (each request is a GitHub call).
 */
export function usePullRequestIntent(prNumber, headSha) {
  const { repoId } = useScope();
  return useQuery({
    queryKey: ["pr", repoId, prNumber, headSha ?? null, "intent"],
    queryFn: ({ signal }) => api.getPullRequestIntent(repoId, prNumber, signal),
    staleTime: 60_000,
  });
}

/** A query against the CURRENT layer at `headSha`; disabled until the status says the layer can be served. */
function usePinned(prNumber, headSha, name, args, fn, enabled = true) {
  const { repoId } = useScope();
  return useQuery({
    queryKey: ["pr", repoId, prNumber, headSha, name, ...args],
    queryFn: ({ signal }) => fn(repoId, signal),
    enabled: !!headSha && enabled,
  });
}

export const usePullRequestSummary = (n, head, enabled) =>
  usePinned(n, head, "summary", [], (id, s) => api.getPullRequestSummary(id, n, head, s), enabled);
export const useChangedFiles = (n, head, enabled) =>
  usePinned(n, head, "files", [], (id, s) => api.listChangedFiles(id, n, head, {}, s), enabled);
export const useChangedSymbols = (n, head, enabled) =>
  usePinned(n, head, "symbols", [], (id, s) => api.listChangedSymbols(id, n, head, {}, s), enabled);
export const useOverrides = (n, head, enabled) =>
  usePinned(n, head, "overrides", [], (id, s) => api.listOverrides(id, n, head, {}, s), enabled);
export const useImpact = (n, head, enabled) =>
  usePinned(n, head, "impact", [], (id, s) => api.getImpact(id, n, head, {}, s), enabled);

// One changed symbol, read on demand when its row is opened.
export const usePrSymbol = (n, head, symbolId, enabled) =>
  usePinned(n, head, "symbol", [symbolId], (id, s) => api.getSymbol(id, n, head, symbolId, s), enabled && !!symbolId);
export const usePrSymbolSource = (n, head, symbolId, enabled) =>
  usePinned(n, head, "symbol-source", [symbolId], (id, s) => api.getSymbolSource(id, n, head, symbolId, s), enabled && !!symbolId);
export const usePrRelationships = (n, head, symbolId, enabled) =>
  usePinned(n, head, "relationships", [symbolId], (id, s) => api.getRelationships(id, n, head, symbolId, s), enabled && !!symbolId);
