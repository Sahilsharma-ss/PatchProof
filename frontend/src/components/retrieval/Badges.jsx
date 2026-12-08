import { CircleHelp, CircleSlash, Clock, FileWarning, Globe, Link2, ShieldCheck, Shuffle } from "lucide-react";

import { REF_STATUS } from "../../utils/refs";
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

const ICONS = { EXACT: ShieldCheck, INFERRED: Link2, AMBIGUOUS: Shuffle, EXTERNAL: Globe, UNRESOLVED: CircleSlash, PENDING: Clock };

/** One of the six reference states (see REF_STATUS). `count` adds a number, `children` overrides the label. */
export function StatusPill({ status, count, children }) {
  const def = REF_STATUS[status] || { label: status || "Unknown", tone: "neutral", meaning: "" };
  return (
    <span title={def.meaning}>
      <StatusBadge tone={def.tone} icon={ICONS[status] || CircleHelp}>{children ?? def.label}{count != null ? ` · ${count}` : ""}</StatusBadge>
    </span>
  );
}

/**
 * How trustworthy a stored reference is. A reference is shown as resolved ONLY when the backend says `resolved`
 * (a resolver stored a result and a target). Everything else is reported as what it is: ambiguous, external,
 * unresolved or pending. Names matching a symbol never make a reference resolved.
 */
export function ReferenceBadge({ item }) {
  const status = item.resolved ? item.resolution : (item.resolution in REF_STATUS ? item.resolution : "PENDING");
  const label = status === "AMBIGUOUS" && item.candidate_count ? `Ambiguous (${item.candidate_count} candidates)` : undefined;
  return (
    <span title={item.resolution_method ? `method: ${item.resolution_method}` : undefined}>
      <StatusPill status={status}>{label}</StatusPill>
    </span>
  );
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
