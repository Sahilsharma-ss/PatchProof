import { keepPreviousData, useInfiniteQuery, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback } from "react";

import { useProject } from "../components/layout/ProjectLayout";
import { generationOf } from "./generation";
import * as api from "../services/retrievalService";

/**
 * Retrieval data hooks. Every cache key is
 *   ["retrieval", repositoryId, generation, <endpoint>, ...arguments]
 * where `generation` identifies the indexed snapshot (commit + time it became READY). A rescan that publishes a
 * new snapshot changes the generation, so an answer about the old commit is never shown for the new one, and
 * switching repositories never reuses another repository's data. `signal` is passed to fetch, so superseded
 * requests are cancelled and their results are ignored.
 */
export function useScope() {
  const { project } = useProject();
  const status = project.status;
  return {
    repoId: String(project.id),
    generation: generationOf(status),
    ready: status?.state === "READY",
    status,
  };
}

function useRetrieval(name, args, fn, { needsReady = true, enabled = true, ...options } = {}) {
  const { repoId, generation, ready } = useScope();
  return useQuery({
    queryKey: ["retrieval", repoId, generation, name, ...args],
    queryFn: ({ signal }) => fn(repoId, signal),
    enabled: enabled && (!needsReady || ready),
    ...options,
  });
}

// ---------------------------------------------------------------- repository level (work before READY)
export const useSummary = () => useRetrieval("summary", [], (id, s) => api.getSummary(id, s), { needsReady: false });
export const useSnapshot = (checkSource = false, enabled = true) =>
  useRetrieval("snapshot", [checkSource], (id, s) => api.getSnapshot(id, { checkSource }, s), { needsReady: false, enabled });
export const useScans = (params) =>
  useRetrieval("scans", [params], (id, s) => api.listScans(id, params, s), { needsReady: false, placeholderData: keepPreviousData });
export const useScan = (scanId) =>
  useRetrieval("scan", [scanId], (id, s) => api.getScan(id, scanId, s), { needsReady: false, enabled: !!scanId });
export const useParseProblems = (params) =>
  useRetrieval("parse-problems", [params], (id, s) => api.listParseProblems(id, params, s), { placeholderData: keepPreviousData });

// -------------------------------------------------------------------------------------------- files
const TREE_PAGE = 100;

/** One directory level, loaded page by page (offset pagination). */
export function useDirectory(path, enabled = true) {
  const { repoId, generation, ready } = useScope();
  return useInfiniteQuery({
    queryKey: ["retrieval", repoId, generation, "tree", path],
    queryFn: ({ pageParam, signal }) => api.getTree(repoId, { path, limit: TREE_PAGE, offset: pageParam }, signal),
    initialPageParam: 0,
    getNextPageParam: (last) => (last.page?.has_more ? last.page.offset + last.page.returned : undefined),
    enabled: enabled && ready,
  });
}

export const useFileDetail = (path) =>
  useRetrieval("file", [path], (id, s) => api.getFile(id, path, s), { enabled: !!path });
export const useFileSymbols = (path) =>
  useRetrieval("file-symbols", [path], (id, s) => api.getFileSymbols(id, path, { tree: true }, s), { enabled: !!path });
export const useFileCalls = (path, offset = 0, limit = 50, enabled = true) =>
  useRetrieval("file-calls", [path, offset, limit], (id, s) => api.getFileCalls(id, path, { limit, offset }, s),
    { enabled: !!path && enabled, placeholderData: keepPreviousData });
export const useFileImports = (path, offset = 0, limit = 50, enabled = true) =>
  useRetrieval("file-imports", [path, offset, limit], (id, s) => api.getFileImports(id, path, { limit, offset }, s),
    { enabled: !!path && enabled, placeholderData: keepPreviousData });
export const useFileSource = (path, startLine, endLine) =>
  useRetrieval("file-source", [path, startLine ?? null, endLine ?? null],
    (id, s) => api.getFileSource(id, path, { startLine, endLine }, s), { enabled: !!path });

// ------------------------------------------------------------------------------------------ symbols
export const useSymbolSearch = (params, enabled = true) =>
  useRetrieval("symbol-search", [params], (id, s) => api.searchSymbols(id, params, s),
    { enabled: enabled && !!params?.q, placeholderData: keepPreviousData });
export const useSymbol = (symbolId) =>
  useRetrieval("symbol", [symbolId], (id, s) => api.getSymbol(id, symbolId, {}, s), { enabled: !!symbolId });
export const useSymbolsByName = (path, qualifiedName, enabled = true) =>
  useRetrieval("symbols-by-name", [path, qualifiedName],
    (id, s) => api.getSymbolsByName(id, { path, qualifiedName }, s), { enabled: enabled && !!path && !!qualifiedName });
export const useSymbolCalls = (symbolId, offset = 0, limit = 50, enabled = true) =>
  useRetrieval("symbol-calls", [symbolId, offset, limit], (id, s) => api.getSymbolCalls(id, symbolId, { limit, offset }, s),
    { enabled: !!symbolId && enabled, placeholderData: keepPreviousData });
export const useSymbolSource = (symbolId, contextLines = 0, enabled = true) =>
  useRetrieval("symbol-source", [symbolId, contextLines], (id, s) => api.getSymbolSource(id, symbolId, { contextLines }, s),
    { enabled: !!symbolId && enabled });
export const useCallSites = (name, offset = 0, limit = 20, enabled = true) =>
  useRetrieval("call-sites", [name, offset, limit], (id, s) => api.getCallSites(id, { name, limit, offset }, s),
    { enabled: !!name && enabled, placeholderData: keepPreviousData });

// ------------------------------------------------------------------------- resolved relationships (R7)
// All of these are on demand (`enabled`): the pages ask only after the user opens a section.
export const useCallers = (symbolId, { status, offset = 0, limit = 25 } = {}, enabled = true) =>
  useRetrieval("callers", [symbolId, status ?? null, offset, limit],
    (id, s) => api.getCallers(id, symbolId, { status, limit, offset }, s), { enabled: !!symbolId && enabled, placeholderData: keepPreviousData });
export const usePossibleCallers = (symbolId, offset = 0, limit = 25, enabled = true) =>
  useRetrieval("possible-callers", [symbolId, offset, limit],
    (id, s) => api.getPossibleCallers(id, symbolId, { limit, offset }, s), { enabled: !!symbolId && enabled, placeholderData: keepPreviousData });
export const useCallees = (symbolId, enabled = true) =>
  useRetrieval("callees", [symbolId], (id, s) => api.getCallees(id, symbolId, s), { enabled: !!symbolId && enabled });
export const useHierarchy = (symbolId, enabled = true) =>
  useRetrieval("hierarchy", [symbolId], (id, s) => api.getHierarchy(id, symbolId, s), { enabled: !!symbolId && enabled });
export const useFileDependencies = (path, enabled = true) =>
  useRetrieval("file-dependencies", [path], (id, s) => api.getFileDependencies(id, path, {}, s), { enabled: !!path && enabled });
export const useFileDependents = (path, enabled = true) =>
  useRetrieval("file-dependents", [path], (id, s) => api.getFileDependents(id, path, {}, s), { enabled: !!path && enabled });
export const useReferenceEvidence = (kind, referenceId, enabled = true) =>
  useRetrieval("evidence", [kind, referenceId],
    (id, s) => (kind === "import" ? api.getImportEvidence(id, referenceId, s) : api.getCallEvidence(id, referenceId, s)),
    { enabled: !!referenceId && enabled });

// ----------------------------------------------------------------------- entities (HTML, CSS, SQL, cross-language)
export const useEntityReferences = (params, enabled = true) =>
  useRetrieval("entity-references", [params], (id, s) => api.listEntityReferences(id, params, s), { enabled, placeholderData: keepPreviousData });
export const useEntityReferenceEvidence = (refId, enabled = true) =>
  useRetrieval("entity-evidence", [refId], (id, s) => api.getEntityReferenceEvidence(id, refId, s), { enabled: !!refId && enabled });
export const useEntity = (symbolId, enabled = true) =>
  useRetrieval("entity", [symbolId], (id, s) => api.getEntity(id, symbolId, s), { enabled: !!symbolId && enabled });
export const useEntityRelations = (symbolId, enabled = true) =>
  useRetrieval("entity-relations", [symbolId], (id, s) => api.getEntityRelations(id, symbolId, s), { enabled: !!symbolId && enabled });

// ---------------------------------------------------------------------------------- dependency graph
export const useGraph = (params, enabled = true) =>
  useRetrieval("graph", [params], (id, s) => api.getGraph(id, params, s), { enabled, placeholderData: keepPreviousData });
/**
 * Several directory levels at once (the folder structure view loads each folder when it is expanded).
 * One page of up to 200 entries per folder; `has_more` on a result means the folder was cut there.
 */
export function useDirectories(paths) {
  const { repoId, generation, ready } = useScope();
  return useQueries({
    queries: paths.map((path) => ({
      queryKey: ["retrieval", repoId, generation, "tree-level", path],
      queryFn: ({ signal }) => api.getTree(repoId, { path, limit: 200 }, signal),
      enabled: ready,
    })),
  });
}
/** Flat symbol list of one file (the graph's file panel lists its functions and classes). */
export const useFileOutline = (path, enabled = true) =>
  useRetrieval("file-outline", [path], (id, s) => api.getFileSymbols(id, path, { tree: false }, s), { enabled: !!path && enabled });

// ------------------------------------------------------------------------------------ cache control
/** Forget everything cached for this repository (used when a rescan starts or finishes). */
export function useInvalidateRepository() {
  const client = useQueryClient();
  const { repoId } = useScope();
  return useCallback(() => client.invalidateQueries({ queryKey: ["retrieval", repoId] }), [client, repoId]);
}
