import { keepPreviousData, useQuery } from "@tanstack/react-query";

import * as api from "../services/usageService";

// While a review is PENDING or RUNNING its counters change: poll until none is.
const ACTIVE = new Set(["PENDING", "RUNNING"]);
const POLL_MS = 5000;

export const hasActive = (statuses) => !!statuses && [...ACTIVE].some((s) => (statuses[s] || 0) > 0);

export function useMyUsage() {
  return useQuery({
    queryKey: ["usage", "me"],
    queryFn: ({ signal }) => api.getMyUsage(signal),
    refetchInterval: (q) => (hasActive(q.state.data?.review_statuses) ? POLL_MS : false),
  });
}

export function useRepositoryUsage(repoId) {
  return useQuery({
    queryKey: ["usage", "repository", String(repoId)],
    queryFn: ({ signal }) => api.getRepositoryUsage(repoId, {}, signal),
    refetchInterval: (q) => (hasActive(q.state.data?.review_statuses) ? POLL_MS : false),
  });
}

export function useReviews(repoId, params) {
  return useQuery({
    queryKey: ["usage", "reviews", String(repoId), params],
    queryFn: ({ signal }) => api.listReviews(repoId, params, signal),
    placeholderData: keepPreviousData,
    refetchInterval: (q) => (q.state.data?.items?.some((r) => ACTIVE.has(r.status)) ? POLL_MS : false),
  });
}

export function useReview(repoId, reviewId) {
  return useQuery({
    queryKey: ["usage", "review", String(repoId), String(reviewId)],
    queryFn: ({ signal }) => api.getReview(repoId, reviewId, signal),
    enabled: !!reviewId,
    refetchInterval: (q) => (ACTIVE.has(q.state.data?.status) ? POLL_MS : false),
  });
}

export function useFindings(repoId, params) {
  return useQuery({
    queryKey: ["usage", "findings", String(repoId), params],
    queryFn: ({ signal }) => api.listFindings(repoId, params, signal),
    placeholderData: keepPreviousData,
  });
}
