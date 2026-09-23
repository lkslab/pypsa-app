import { Ban, Check, CircleAlert, Clock, Loader2, TriangleAlert } from "lucide-react"
import type { LucideIcon } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Progress } from "@/components/ui/progress"
import { percentOf } from "@/lib/format"
import { OUTCOME_LABEL } from "@/lib/monitor-status"
import type { MonitorOutcomeStatus } from "@/lib/monitor-status"
import { RUN_STATUS_LABEL } from "@/lib/run-status"
import type { RunStatus } from "@/lib/api/client"
import { cn } from "@/lib/utils"

const STATUS_STYLES: Record<RunStatus, string> = {
  QUEUED: "bg-secondary text-secondary-foreground",
  RUNNING: "bg-info/10 text-info",
  COMPLETED: "bg-success/10 text-success",
  FAILED: "bg-destructive/10 text-destructive",
  CANCELLED: "bg-secondary text-muted-foreground",
  CRASHED: "bg-destructive/10 text-destructive",
}

/**
 * The badge reduced to a glyph, for panels too narrow for words. Distinct shapes
 * as well as colours, since a panel at 20rem was showing "preparing",
 * "collecting" and "completed" as the same green dot.
 */
const STATUS_GLYPH: Record<RunStatus, { icon: LucideIcon; className: string }> = {
  QUEUED: { icon: Clock, className: "text-muted-foreground" },
  RUNNING: { icon: Loader2, className: "animate-spin text-info" },
  COMPLETED: { icon: Check, className: "text-success" },
  // FAILED = the run itself failed; CRASHED = the run could not be created/dispatched.
  // Same red, distinct glyph shape so the two are told apart at a glance.
  FAILED: { icon: CircleAlert, className: "text-destructive" },
  CANCELLED: { icon: Ban, className: "text-muted-foreground" },
  CRASHED: { icon: TriangleAlert, className: "text-destructive" },
}

export function RunStatusBadge({ status }: { status: RunStatus }) {
  const { icon: Icon } = STATUS_GLYPH[status]
  return (
    <Badge className={STATUS_STYLES[status]}>
      <Icon aria-hidden />
      {RUN_STATUS_LABEL[status]}
    </Badge>
  )
}

export function RunStatusDot({ status, className }: { status: RunStatus; className?: string }) {
  const { icon: Icon, className: tint } = STATUS_GLYPH[status]
  const label = RUN_STATUS_LABEL[status]
  // The dot is the only status indicator in a narrow dock, so it carries the
  // label for anyone not reading colour.
  return (
    <Icon
      role="img"
      aria-label={label}
      focusable="false"
      className={cn("size-3.5 shrink-0", tint, className)}
    >
      <title>{label}</title>
    </Icon>
  )
}

/** Mirrors STATUS_GLYPH, keyed on a settled monitor outcome instead of a live run status. */
const OUTCOME_GLYPH: Record<MonitorOutcomeStatus, { icon: LucideIcon; className: string }> = {
  finished: { icon: Check, className: "text-success" },
  failed: { icon: CircleAlert, className: "text-destructive" },
  timed_out: { icon: Clock, className: "text-muted-foreground" },
  cancelled: { icon: Ban, className: "text-muted-foreground" },
}

/** Mirrors RunStatusDot's shape for a settled monitor outcome instead of a live run status. */
export function OutcomeDot({ status }: { status: MonitorOutcomeStatus }) {
  const { icon: Icon, className: tint } = OUTCOME_GLYPH[status]
  const label = OUTCOME_LABEL[status]
  return (
    <Icon role="img" aria-label={label} focusable="false" className={cn("size-3.5 shrink-0", tint)}>
      <title>{label}</title>
    </Icon>
  )
}

export function RunProgress({ finished, total }: { finished?: number | null; total?: number | null }) {
  if (!total) return <span className="text-xs text-muted-foreground">–</span>
  return (
    <div className="flex items-center gap-2">
      <Progress value={percentOf(finished, total)} className="w-20" />
      <span className="text-xs tabular-nums text-muted-foreground">
        {finished ?? 0}/{total} · {percentOf(finished, total)}%
      </span>
    </div>
  )
}
