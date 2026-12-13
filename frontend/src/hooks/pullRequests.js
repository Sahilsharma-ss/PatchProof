import { useEffect, useRef } from "react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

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

// The AI review job: polled fast while one is queued or running, slowly otherwise (an automatic review can start at any time).
const REVIEW_ACTIVE_POLL_MS = 3000;
const REVIEW_IDLE_POLL_MS = 15_000;

export function useReviewStatus(prNumber) {
  const { repoId } = useScope();
  return useQuery({
    queryKey: ["pr", repoId, prNumber, "review-status"],
    queryFn: ({ signal }) => api.getReviewStatus(repoId, prNumber, signal),
    retry: false,
    refetchInterval: (q) => (q.state.error ? false : q.state.data?.active_job ? REVIEW_ACTIVE_POLL_MS : REVIEW_IDLE_POLL_MS),
  });
}

/** Start (or join) a manual review. The button stays disabled while the request is in flight, and the backend coalesces. */
export function useRequestReview(prNumber) {
  const { repoId } = useScope();
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ rerun = false } = {}) => api.requestReview(repoId, prNumber, { rerun }),
    onSettled: () => {
      client.invalidateQueries({ queryKey: ["pr", repoId, prNumber, "review-status"] });
      client.invalidateQueries({ queryKey: ["usage", "reviews", String(repoId)] });
    },
  });
}

export function useReviewStatusRefresh(repoId, status) {
  // A job that starts, finishes or changes means new review rows (or findings): refresh the lists on this page.
  const client = useQueryClient();
  const job = status?.active_job;
  const last = status?.last_job;
  const key = `${job?.job_id || ""}:${job?.status || ""}:${last?.job_id || ""}:${last?.status || ""}`;
  const previous = useRef(key);
  useEffect(() => {
    if (previous.current === key) return;
    previous.current = key;
    client.invalidateQueries({ queryKey: ["usage", "reviews", String(repoId)] });
    client.invalidateQueries({ queryKey: ["usage", "findings", String(repoId)] });
  }, [client, key, repoId]);
}

/** Status, request and list refresh for the review card of the PR page. */
export function useReviewControl(repoId, n) {
  const status = useReviewStatus(n);
  const mutation = useRequestReview(n);
  const data = status.isError ? null : status.data;
  useReviewStatusRefresh(repoId, data);
  return { status: data, mutation };
}
