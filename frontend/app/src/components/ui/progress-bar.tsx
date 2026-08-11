import { cn } from "@/lib/utils"

/**
 * A determinate bar. Takes a percentage already clamped by its caller, since what
 * counts as complete differs — finished jobs of a run, steps of a background task.
 */
export function ProgressBar({ pct, className }: { pct: number; className?: string }) {
  return (
    <div className={cn("h-1.5 overflow-hidden rounded bg-secondary", className)}>
      <div className="h-full bg-primary" style={{ width: `${pct}%` }} />
    </div>
  )
}

/** Whole percent of `total`, floored at 0 and capped at 100. */
export const percentOf = (done: number | null | undefined, total: number) =>
  Math.max(0, Math.min(100, Math.round(((done ?? 0) / total) * 100)))
