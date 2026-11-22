import { Progress } from "@/components/ui/progress"
import { formatBytes, percentOf } from "@/lib/format"

/** Bytes on the hub over the total with a bar, in place of a filling file's size. */
export function FillProgress({ done, total }: { done?: number | null; total?: number | null }) {
  const percent = total ? percentOf(done, total) : 0
  const bytes = `${formatBytes(done ?? 0)} / ${formatBytes(total ?? 0)}`
  return (
    <span
      className="flex shrink-0 items-center gap-1.5 text-2xs text-muted-foreground tabular-nums"
      title={bytes}
    >
      {/* A phone keeps room for the name with the percent alone. */}
      <span className="md:hidden">{percent}%</span>
      <span className="hidden md:inline">{bytes}</span>
      <Progress value={percent} className="w-12" aria-label="Fetch progress" />
    </span>
  )
}
