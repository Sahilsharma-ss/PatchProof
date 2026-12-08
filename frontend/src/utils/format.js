export function timeAgo(iso) {
  if (!iso) return null;
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return null;
  const s = Math.round((Date.now() - then) / 1000);
  if (s < 45) return "just now";
  // [upper bound in seconds, seconds per unit, unit name]
  const steps = [
    [3600, 60, "minute"], [86400, 3600, "hour"], [2592000, 86400, "day"], [31536000, 2592000, "month"],
  ];
  for (const [limit, divisor, name] of steps) {
    if (s < limit) {
      const n = Math.max(1, Math.round(s / divisor));
      return `${n} ${name}${n === 1 ? "" : "s"} ago`;
    }
  }
  const years = Math.round(s / 31536000);
  return `${years} year${years === 1 ? "" : "s"} ago`;
}

export function fullDate(iso) {
  if (!iso) return "";
  return new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

export const shortSha = (sha) => (sha ? sha.slice(0, 7) : null);

/** "1.4 s" / "2 min 5 s" between two ISO timestamps, or null when either is missing. */
export function durationBetween(startIso, endIso) {
  if (!startIso || !endIso) return null;
  const ms = new Date(endIso) - new Date(startIso);
  if (!Number.isFinite(ms) || ms < 0) return null;
  const s = ms / 1000;
  if (s < 60) return `${s < 10 ? s.toFixed(1) : Math.round(s)} s`;
  const m = Math.floor(s / 60);
  return `${m} min ${Math.round(s - m * 60)} s`;
}

export const ownerOf = (fullName) => (fullName ? fullName.split("/")[0] : "");

export const nf = new Intl.NumberFormat();
