// Scan status (as returned by the backend) -> badge tone and label.
export const SCAN_TONES = {
  COMPLETED: ["success", "Completed"],
  COMPLETED_WITH_ERRORS: ["warning", "Completed with errors"],
  RUNNING: ["info", "Running"],
  FAILED: ["danger", "Failed"],
};

export const SCAN_TYPE_LABELS = {
  FULL: "Initial or full scan",
  INCREMENTAL: "Incremental scan",
  PR_OVERLAY: "Pull request overlay scan",
};
