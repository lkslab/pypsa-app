import { Clock } from "lucide-react"
import { formatDuration } from "@/lib/format"
import { useTick } from "@/lib/use-tick"

/** Elapsed run time, ticking each second while live and frozen once terminal. */
export function DurationChip({
  startedAt,
  completedAt,
  terminal,
}: {
  startedAt: string
  completedAt?: string | null
  terminal: boolean
}) {
  useTick(!terminal)
  return (
    <span className="flex items-center gap-1">
      <Clock className="size-3.5" />
      {formatDuration(startedAt, terminal ? completedAt : undefined)}
    </span>
  )
}
