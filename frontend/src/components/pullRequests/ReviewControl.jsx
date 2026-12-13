import { Loader2, Play, RotateCcw } from "lucide-react";

import { Button } from "../common/Button";
import { Notice } from "../common/feedback";

/**
 * The AI review job of one pull request (backend: GET /pulls/{n}/review-status, POST /pulls/{n}/reviews).
 *
 *   button   OWNER only: "Run review", "Run again" once the current commit has a finished review, "Retry review" after a
 *            failed job. While a job is queued or running the button is replaced by its state, so repeated clicks cannot
 *            queue more (the backend also returns the existing job).
 *   notices  why the last job did not review, why automatic reviews stopped, and request errors.
 *
 * When the status endpoint is missing (an older backend) nothing is shown and the page works as before.
 */
const SKIPPED = {
  REQUESTER_NOT_AUTHORIZED: "The review was not run: the person who asked is no longer an owner of the repository.",
  LAYER_NOT_CURRENT: "The review was not run: the analysis of this pull request did not finish updating in time. Try again shortly.",
  PR_CLOSED: "The review was not run: the pull request is closed.",
  NO_LAYER: "The review was not run: this pull request has no analysis yet.",
  PR_STATE_UNKNOWN: "The review was not run: the pull request's state is not known yet.",
  FREE_TIER_REFUSED: "The review was not run: the free AI provider tier is only used for opted-in public repositories whose visibility GitHub confirms.",
};
const AUTOMATIC = {
  ATTEMPTS_EXHAUSTED: "Automatic review stopped after repeated attempts at this commit. An owner can run it manually.",
  JOB_FAILED: "The automatic review job for this commit failed. An owner can run it manually.",
};

export function ReviewJobState({ job }) {
  if (!job) return null;
  const text = job.status === "RUNNING" ? "Review running…" : job.waiting_for_layer ? "Waiting for the analysis to update…" : "Review queued…";
  return (
    <span role="status" className="inline-flex items-center gap-2 text-sm text-muted">
      <Loader2 size={15} className="animate-spin" aria-hidden="true" /> {text}
    </span>
  );
}

/** The button (or the running job's state), for the card's header. */
export function ReviewAction({ n, status, mutation }) {
  if (!status?.available) return null;
  if (status.active_job) return <ReviewJobState job={status.active_job} />;
  if (!status.can_trigger) return null;
  const closed = status.pr_state?.state === "CLOSED";
  const failed = status.last_job && (status.last_job.status === "FAILED" || status.last_job.outcome === "FAILED");
  const rerun = !!status.reviewed;
  const label = mutation.isPending ? "Starting…" : rerun ? "Run again" : failed ? "Retry review" : "Run review";
  const Icon = rerun || failed ? RotateCcw : Play;
  return (
    <Button size="sm" loading={mutation.isPending} disabled={closed} title={closed ? "The pull request is closed" : undefined}
      onClick={() => mutation.mutate({ rerun })} aria-label={`${label} for pull request #${n}`}>
      {!mutation.isPending && <Icon size={15} aria-hidden="true" />} {label}
    </Button>
  );
}

/** Notices about the job, shown above the list of reviews. */
export function ReviewNotices({ status, mutation }) {
  const out = [];
  const err = mutation.error;
  if (err) {
    const title = err.code === "ALREADY_REVIEWED" ? "Already reviewed" : err.status === 403 ? "Not allowed" : "Could not start the review";
    out.push(<Notice key="err" tone="warning" title={title}>{err.message}</Notice>);
  }
  if (status?.available && !status.active_job) {
    const last = status.last_job;
    if (last?.status === "FAILED") {
      out.push(<Notice key="failed" tone="warning" title="The last review job failed">{last.error || "See the worker log."}</Notice>);
    } else if (last?.outcome && SKIPPED[last.outcome] && last.trigger === "MANUAL") {
      out.push(<Notice key="skipped" tone="info" title="Review not run">{SKIPPED[last.outcome]}</Notice>);
    }
    if (AUTOMATIC[status.automatic]) {
      out.push(<Notice key="auto" tone="info" title="Automatic review stopped">{AUTOMATIC[status.automatic]}</Notice>);
    }
  }
  if (!out.length) return null;
  return <div className="mb-3 space-y-2">{out}</div>;
}
