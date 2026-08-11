import { Loader2 } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { percentOf, ProgressBar } from "@/components/ui/progress-bar"
import type { RunStatus } from "@/lib/api/client"
import { cn } from "@/lib/utils"

const STATUS_STYLES: Record<RunStatus, string> = {
  PENDING: "bg-secondary text-secondary-foreground",
  SETUP: "bg-green-100 text-green-800 dark:bg-green-900 dark:text-green-200",
  RUNNING: "bg-green-100 text-green-800 dark:bg-green-900 dark:text-green-200",
  UPLOADING: "bg-green-100 text-green-800 dark:bg-green-900 dark:text-green-200",
  COMPLETED: "bg-primary text-primary-foreground",
  FAILED: "bg-destructive text-white",
  ERROR: "bg-destructive text-white",
  CANCELLED: "bg-secondary text-muted-foreground",
}

/** The badge's colour, reduced to a dot for when there is no room for words. */
const STATUS_COLOR: Record<RunStatus, string> = {
  PENDING: "bg-muted-foreground",
  SETUP: "bg-primary",
  RUNNING: "bg-primary",
  UPLOADING: "bg-primary",
  COMPLETED: "bg-primary",
  FAILED: "bg-destructive",
  ERROR: "bg-destructive",
  CANCELLED: "bg-muted-foreground",
}

export function RunStatusBadge({ status }: { status: RunStatus }) {
  return (
    <Badge className={STATUS_STYLES[status]}>
      {status.charAt(0) + status.slice(1).toLowerCase()}
    </Badge>
  )
}

export function RunStatusDot({ status, className }: { status: RunStatus; className?: string }) {
  if (status === "RUNNING") {
    return <Loader2 className={cn("size-3 shrink-0 animate-spin text-primary", className)} />
  }
  return (
    <span
      className={cn("size-2 shrink-0 rounded-full", STATUS_COLOR[status], className)}
    />
  )
}

export function RunProgress({ finished, total }: { finished?: number | null; total?: number | null }) {
  if (!total) return <span className="text-xs text-muted-foreground">–</span>
  return (
    <div className="flex items-center gap-2">
      <ProgressBar pct={percentOf(finished, total)} className="w-20" />
      <span className="text-xs tabular-nums text-muted-foreground">
        {finished ?? 0}/{total}
      </span>
    </div>
  )
}
