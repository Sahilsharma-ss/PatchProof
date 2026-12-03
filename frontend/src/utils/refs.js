/** A reference counts as resolved only with one of these stored results (matches the backend's RESOLVED_STATES). */
export const RESOLVED = ["EXACT", "INFERRED"];
export const sumKeys = (obj, keys) => keys.reduce((n, k) => n + (obj?.[k] || 0), 0);
