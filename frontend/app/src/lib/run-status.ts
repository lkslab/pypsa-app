import type { RunStatus } from "@/lib/api/client"

const TERMINAL: ReadonlySet<RunStatus> = new Set(["COMPLETED", "FAILED", "CANCELLED", "CRASHED"])

/**
 * One vocabulary for run state, shared by the badge, the compact dot and the
 * status facet. The backend's names are pipeline internals, so they are
 * translated once here rather than title-cased at each call site.
 */
export const RUN_STATUS_LABEL: Record<RunStatus, string> = {
  QUEUED: "Queued",
  RUNNING: "Running",
  COMPLETED: "Completed",
  FAILED: "Failed",
  CANCELLED: "Cancelled",
  CRASHED: "Error",
}

/**
 * The label for a run, "Cancelling" while a cancel is requested and the worker
 * has not settled the run yet. A terminal run never reads as cancelling.
 */
export function runStatusLabel(status: RunStatus, cancelling?: boolean): string {
  return cancelling && !TERMINAL.has(status) ? "Cancelling" : RUN_STATUS_LABEL[status]
}
