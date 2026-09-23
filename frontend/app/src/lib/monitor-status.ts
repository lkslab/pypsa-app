import { createElement } from "react"
import { Ban, Check, CircleAlert, Clock } from "lucide-react"
import type { LucideIcon } from "lucide-react"
import type { TaskRefPart } from "@/lib/api/client"
import { cn } from "@/lib/utils"

/**
 * One vocabulary for a settled monitor's outcome - a run, task or subagent
 * that finished, failed, timed out or was cancelled - shared by the outcome
 * dot and every monitor chip's label.
 */
export type MonitorOutcomeStatus = TaskRefPart["status"]

export const OUTCOME_LABEL: Record<MonitorOutcomeStatus, string> = {
  finished: "Finished",
  failed: "Failed",
  timed_out: "Timed out",
  cancelled: "Cancelled",
}

export const OUTCOME_GLYPH: Record<MonitorOutcomeStatus, { icon: LucideIcon; className: string }> = {
  finished: { icon: Check, className: "text-success" },
  failed: { icon: CircleAlert, className: "text-destructive" },
  timed_out: { icon: Clock, className: "text-muted-foreground" },
  cancelled: { icon: Ban, className: "text-muted-foreground" },
}

/** Mirrors RunStatusDot's shape for a settled monitor outcome instead of a live run status. */
export function OutcomeDot({ status }: { status: MonitorOutcomeStatus }) {
  const { icon: Icon, className: tint } = OUTCOME_GLYPH[status]
  const label = OUTCOME_LABEL[status]
  return createElement(
    Icon,
    { role: "img", "aria-label": label, focusable: "false", className: cn("size-3.5 shrink-0", tint) },
    createElement("title", null, label),
  )
}
