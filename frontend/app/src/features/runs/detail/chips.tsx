import { useEffect, useState } from "react"
import { Clock, Globe, Lock } from "lucide-react"
import { formatDuration } from "@/lib/format"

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
  const [, tick] = useState(0)
  useEffect(() => {
    if (terminal) return
    const t = setInterval(() => tick((n) => n + 1), 1000)
    return () => clearInterval(t)
  }, [terminal])
  return (
    <span className="flex items-center gap-1">
      <Clock className="size-3.5" />
      {formatDuration(startedAt, terminal ? completedAt : undefined)}
    </span>
  )
}

export const VisibilityIcon = ({
  visibility,
  className,
}: {
  visibility: string
  className: string
}) => (visibility === "public" ? <Globe className={className} /> : <Lock className={className} />)
