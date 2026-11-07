import { Ban, Check, CircleAlert, Clock, Loader2, TriangleAlert } from "lucide-react"
import type { LucideIcon } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import type { BadgeVariant } from "@/components/ui/badge-variants"
import { Progress } from "@/components/ui/progress"
import { percentOf } from "@/lib/format"
import { OUTCOME_LABEL } from "@/lib/monitor-status"
import type { MonitorOutcomeStatus } from "@/lib/monitor-status"
import { runStatusLabel } from "@/lib/run-status"
import type { RunStatus } from "@/lib/api/types"
import { cn } from "@/lib/utils"

const STATUS_VARIANT: Record<RunStatus, BadgeVariant> = {
  QUEUED: "secondary",
  RUNNING: "info",
  COMPLETED: "success",
  FAILED: "destructive",
  CANCELLED: "muted",
  CRASHED: "destructive",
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

export function RunStatusBadge({
  status,
  cancelling,
}: {
  status: RunStatus
  cancelling?: boolean
}) {
  const { icon: Icon } = STATUS_GLYPH[status]
  return (
    <Badge variant={STATUS_VARIANT[status]}>
      <Icon aria-hidden />
      {runStatusLabel(status, cancelling)}
    </Badge>
  )
}

export function RunStatusDot({
  status,
  cancelling,
  title,
  className,
}: {
  status: RunStatus
  cancelling?: boolean
  /** Overrides the status label as both the accessible name and the tooltip, e.g. to append a status reason. */
  title?: string
  className?: string
}) {
  const { icon: Icon, className: liveTint } = STATUS_GLYPH[status]
  // A cancelling run keeps spinning, in the Cancelled tint, until the worker settles it.
  const tint =
    cancelling && status === "RUNNING"
      ? cn("animate-spin", STATUS_GLYPH.CANCELLED.className)
      : liveTint
  const label = title ?? runStatusLabel(status, cancelling)
  // The dot is the only status indicator in a narrow dock, so it carries the
  // label for anyone not reading colour. Both live on the icon itself (its own
  // aria-label and svg <title>), not a wrapping element — an ancestor's title
  // attribute does not reliably win the tooltip over the svg's own <title>.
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

export function RunProgress({
  finished,
  total,
}: {
  finished?: number | null
  total?: number | null
}) {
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
