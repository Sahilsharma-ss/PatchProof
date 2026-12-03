import { CircleHelp, FileWarning, ShieldCheck, ShieldAlert, Shuffle } from "lucide-react";

import { StatusBadge } from "../common/StatusBadge";

const PARSE = {
  PARSED: ["success", "Parsed"],
  PARTIAL: ["warning", "Partially parsed"],
  FAILED: ["danger", "Parse failed"],
  UNSUPPORTED: ["neutral", "Unsupported language"],
  SKIPPED: ["neutral", "Skipped"],
};

/** `status` is the backend parse status (PARSED, PARTIAL, FAILED, ...). */
export function ParseBadge({ status }) {
  const [tone, label] = PARSE[status] || ["neutral", status || "Unknown"];
  return <StatusBadge tone={tone}>{label}</StatusBadge>;
}

/**
 * How trustworthy a reference is. A reference is shown as resolved ONLY when the backend says `resolved`
 * (a resolver stored a result and a target). Everything else is an extracted, unverified reference.
 */
export function ReferenceBadge({ item }) {
  if (item.resolved) {
    return <StatusBadge tone="success" icon={ShieldCheck}>Resolved ({item.resolution}{item.resolution_method ? `, ${item.resolution_method}` : ""})</StatusBadge>;
  }
  switch (item.resolution) {
    case "AMBIGUOUS":
      return <StatusBadge tone="warning" icon={Shuffle}>Ambiguous{item.candidate_count ? ` (${item.candidate_count} candidates)` : ""} · not verified</StatusBadge>;
    case "EXTERNAL":
      return <StatusBadge tone="neutral" icon={CircleHelp}>External · not verified</StatusBadge>;
    case "UNRESOLVED":
      return <StatusBadge tone="neutral" icon={ShieldAlert}>Unresolved</StatusBadge>;
    default:
      return <StatusBadge tone="neutral" icon={CircleHelp}>Raw · pending, not resolved</StatusBadge>;
  }
}

const INTEGRITY = {
  VERIFIED: ["success", "Matches indexed content"],
  MISMATCH: ["warning", "Differs from indexed content"],
  UNVERIFIED: ["neutral", "Not verified"],
};

export function IntegrityBadge({ value }) {
  const [tone, label] = INTEGRITY[value] || ["neutral", value];
  return <StatusBadge tone={tone} icon={value === "MISMATCH" ? FileWarning : undefined}>{label}</StatusBadge>;
}
