import { request } from "./api";

/**
 * Read-only repository retrieval API (backend/app/routes/retrieval.py). `repositoryId` is the GitHub
 * repository id, the same id the onboarding endpoints use. Every response is
 *   { snapshot: { kind, status, commit_sha, branch_name, indexed_at } | null, data, page? }
 * Services return the whole envelope so the UI can show which commit an answer came from.
 */
function qs(params) {
  const q = new URLSearchParams();
  Object.entries(params || {}).forEach(([k, v]) => {
    if (v !== undefined && v !== null && v !== "") q.set(k, String(v));
  });
  const s = q.toString();
  return s ? `?${s}` : "";
}

const base = (id) => `/api/repositories/${encodeURIComponent(id)}`;
const get = (id, tail, params, signal) => request(`${base(id)}/${tail}${qs(params)}`, { signal });

export const getSummary = (id, signal) => get(id, "summary", null, signal);
export const getSnapshot = (id, { checkSource = false } = {}, signal) =>
  get(id, "snapshot", { check_source: checkSource ? "true" : undefined }, signal);

export const listScans = (id, { limit, offset, status } = {}, signal) => get(id, "scans", { limit, offset, status }, signal);
export const getScan = (id, scanId, signal) => get(id, `scans/${encodeURIComponent(scanId)}`, null, signal);
export const listParseProblems = (id, { status, limit, offset } = {}, signal) =>
  get(id, "parse-problems", { status, limit, offset }, signal);

export const getTree = (id, { path = "", limit, offset } = {}, signal) => get(id, "tree", { path, limit, offset }, signal);
export const listFiles = (id, params = {}, signal) => get(id, "files", params, signal);
export const getFile = (id, path, signal) => get(id, "file", { path }, signal);
export const getFileSymbols = (id, path, { tree = false } = {}, signal) =>
  get(id, "file/symbols", { path, tree: tree ? "true" : undefined }, signal);
export const getFileCalls = (id, path, { limit, offset } = {}, signal) => get(id, "file/calls", { path, limit, offset }, signal);
export const getFileImports = (id, path, { limit, offset } = {}, signal) => get(id, "file/imports", { path, limit, offset }, signal);
export const getFileSource = (id, path, { startLine, endLine } = {}, signal) =>
  get(id, "file/source", { path, start_line: startLine, end_line: endLine }, signal);

export const searchSymbols = (id, params = {}, signal) => get(id, "symbols/search", params, signal);
export const getSymbolsByName = (id, { path, qualifiedName, line, definitionIndex }, signal) =>
  get(id, "symbols/by-name", { path, qualified_name: qualifiedName, line, definition_index: definitionIndex }, signal);
export const getSymbol = (id, symbolId, { include = "children,variables" } = {}, signal) =>
  get(id, `symbols/${encodeURIComponent(symbolId)}`, { include }, signal);
export const getSymbolCalls = (id, symbolId, { limit, offset } = {}, signal) =>
  get(id, `symbols/${encodeURIComponent(symbolId)}/calls`, { limit, offset }, signal);
export const getSymbolSource = (id, symbolId, { contextLines } = {}, signal) =>
  get(id, `symbols/${encodeURIComponent(symbolId)}/source`, { context_lines: contextLines }, signal);

export const getCallSites = (id, { name, pathPrefix, limit, offset }, signal) =>
  get(id, "references/call-sites", { name, path_prefix: pathPrefix, limit, offset }, signal);

// ------------------------------------------------------------------------- resolved relationships (R7)
const sym = (symbolId) => `symbols/${encodeURIComponent(symbolId)}`;
export const getCallers = (id, symbolId, { status, isTest, pathPrefix, limit, offset } = {}, signal) =>
  get(id, `${sym(symbolId)}/callers`, { status, is_test: isTest, path_prefix: pathPrefix, limit, offset }, signal);
export const getPossibleCallers = (id, symbolId, { limit, offset } = {}, signal) =>
  get(id, `${sym(symbolId)}/possible-callers`, { limit, offset }, signal);
export const getCallees = (id, symbolId, signal) => get(id, `${sym(symbolId)}/callees`, null, signal);
export const getHierarchy = (id, symbolId, signal) => get(id, `${sym(symbolId)}/hierarchy`, null, signal);
export const getFileDependencies = (id, path, { limit, offset } = {}, signal) =>
  get(id, "file/dependencies", { path, limit, offset }, signal);
export const getFileDependents = (id, path, { limit, offset } = {}, signal) =>
  get(id, "file/dependents", { path, limit, offset }, signal);
export const getCallEvidence = (id, callId, signal) => get(id, `references/calls/${encodeURIComponent(callId)}/evidence`, null, signal);
export const getImportEvidence = (id, importId, signal) => get(id, `references/imports/${encodeURIComponent(importId)}/evidence`, null, signal);

// ------------------------------------------------------------------------- entities (HTML, CSS, SQL, cross-language; docs/17)
export const listEntityReferences = (id, { kind, status, reason, path, sourceSymbolId, targetSymbolId, limit, offset } = {}, signal) =>
  get(id, "entity-references", { kind, status, reason, path, source_symbol_id: sourceSymbolId, target_symbol_id: targetSymbolId, limit, offset }, signal);
export const getEntityReferenceEvidence = (id, refId, signal) => get(id, `entity-references/${encodeURIComponent(refId)}/evidence`, null, signal);
export const getEntity = (id, symbolId, signal) => get(id, `entities/${encodeURIComponent(symbolId)}`, null, signal);
export const getEntityRelations = (id, symbolId, signal) => get(id, `entities/${encodeURIComponent(symbolId)}/relations`, null, signal);

// ------------------------------------------------------------------------- dependency graph (GET /graph)
// level: folder | file | symbol. focus: folder path, file path or symbol id. kinds: comma list of import,call,inherit,reference.
export const getGraph = (id, { level, focus, depth, direction, kinds, maxNodes } = {}, signal) =>
  get(id, "graph", { level, focus, depth, direction, kinds, max_nodes: maxNodes }, signal);
