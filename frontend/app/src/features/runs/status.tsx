import { Ban, Check, CircleAlert, Clock, Loader2, TriangleAlert, Wrench } from "lucide-react"
import type { LucideIcon } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Progress } from "@/components/ui/progress"
import { percentOf } from "@/lib/format"
import type { RunStatus } from "@/lib/api/client"
import { cn } from "@/lib/utils"

/**
 * One vocabulary for run state, shared by the badge, the compact dot and the
 * status facet. The backend's names are pipeline internals, so they are
 * translated once here rather than title-cased at each call site.
 */
export const RUN_STATUS_LABEL: Record<RunStatus, string> = {
  PENDING: "Queued",
  SETUP: "Preparing",
  RUNNING: "Running",
  COMPLETED: "Completed",
  FAILED: "Failed",
  ERROR: "Error",
  CANCELLED: "Cancelled",
}

const STATUS_STYLES: Record<RunStatus, string> = {
  PENDING: "bg-secondary text-secondary-foreground",
  SETUP: "bg-amber-100 text-amber-900 dark:bg-amber-950 dark:text-amber-200",
  RUNNING: "bg-sky-100 text-sky-900 dark:bg-sky-950 dark:text-sky-200",
  COMPLETED: "bg-primary text-primary-foreground",
  // The dark-mode destructive token is a light red, so white text on it fails
  // contrast; pin the pairing per scheme instead of inheriting it.
  FAILED: "bg-destructive text-white dark:bg-red-950 dark:text-red-100",
  ERROR: "bg-destructive text-white dark:bg-red-950 dark:text-red-100",
  CANCELLED: "bg-secondary text-muted-foreground",
}

/**
 * The badge reduced to a glyph, for panels too narrow for words. Distinct shapes
 * as well as colours, since a panel at 20rem was showing "preparing",
 * "collecting" and "completed" as the same green dot.
 */
const STATUS_GLYPH: Record<RunStatus, { icon: LucideIcon; className: string }> = {
  PENDING: { icon: Clock, className: "text-muted-foreground" },
  SETUP: { icon: Wrench, className: "text-amber-600 dark:text-amber-400" },
  RUNNING: { icon: Loader2, className: "animate-spin text-sky-600 dark:text-sky-400" },
  COMPLETED: { icon: Check, className: "text-primary" },
  // FAILED = the run itself failed; ERROR = the run could not be created/dispatched.
  // Same red, distinct glyph shape so the two are told apart at a glance.
  FAILED: { icon: CircleAlert, className: "text-destructive" },
  ERROR: { icon: TriangleAlert, className: "text-destructive" },
  CANCELLED: { icon: Ban, className: "text-muted-foreground" },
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
