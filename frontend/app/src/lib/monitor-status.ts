import type { CloneRefPart } from "@/lib/api/client"

/**
 * One vocabulary for a settled monitor's outcome - a run, clone or subagent
 * that finished, failed, timed out or was cancelled - shared by the outcome
 * dot (`components/run-status.tsx`) and every monitor chip's label.
 */
export type MonitorOutcomeStatus = CloneRefPart["status"]

export const OUTCOME_LABEL: Record<MonitorOutcomeStatus, string> = {
  finished: "Finished",
  failed: "Failed",
  timed_out: "Timed out",
  cancelled: "Cancelled",
}
