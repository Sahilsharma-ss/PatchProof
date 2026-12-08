import {
  CheckCircle2, CircleDot, Clock, Loader2, MinusCircle, Sparkles, TriangleAlert, XCircle,
} from "lucide-react";

/**
 * Status is always shown as icon + text + color, never color alone.
 * Tones: success (verified/ready) | danger (failed/critical) | warning (attention)
 *        info (running) | neutral (inactive/unverified) | ai (agent activity)
 */
const tones = {
  success: "bg-success-soft text-success",
  danger: "bg-danger-soft text-danger",
  warning: "bg-warning-soft text-warning",
  info: "bg-info-soft text-info",
  neutral: "bg-neutral-soft text-neutral",
  ai: "bg-ai-soft text-ai",
};

const defaultIcons = {
  success: CheckCircle2, danger: XCircle, warning: TriangleAlert,
  info: CircleDot, neutral: MinusCircle, ai: Sparkles,
};

export function StatusBadge({ tone = "neutral", icon, spinning = false, children, className = "" }) {
  const Icon = icon || defaultIcons[tone];
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-medium ${tones[tone]} ${className}`}
    >
      <Icon size={13} className={spinning ? "animate-spin" : ""} aria-hidden="true" />
      {children}
    </span>
  );
}

/** Backend onboarding state -> badge. Wording says what is really known. */
const INDEX_STATES = {
  READY: { tone: "success", label: "Indexed" },
  SCANNING: { tone: "info", label: "Scanning", icon: Loader2, spinning: true },
  PREPARING: { tone: "info", label: "Preparing", icon: Clock },
  FAILED: { tone: "danger", label: "Failed" },
  NOT_STARTED: { tone: "neutral", label: "Not indexed" },
};

export function IndexStatusBadge({ state }) {
  const s = INDEX_STATES[state] || { tone: "neutral", label: "Unknown" };
  return (
    <StatusBadge tone={s.tone} icon={s.icon} spinning={s.spinning}>
      {s.label}
    </StatusBadge>
  );
}

export function VisibilityBadge({ isPrivate }) {
  return <StatusBadge tone="neutral" icon={undefined}>{isPrivate ? "Private" : "Public"}</StatusBadge>;
}
