import { useEffect, useRef, useState } from "react"
import { ArrowDownToLine, Copy, X } from "lucide-react"
import { Button } from "@/components/ui/button"
import { copyToClipboard } from "@/lib/clipboard"
import { cn } from "@/lib/utils"
import { isErrorLine } from "./timeline-model"

export interface LogLine {
  n: number // the line's number in the whole console, stable across buffer drops
  text: string
}

/**
 * The console lines of one row or one job, opened from the timeline and
 * closed with its cross. While the run is live it follows the tail until the
 * viewer scrolls up, and picks it up again at the bottom. Key it by what it
 * shows, so following restarts with each new pick.
 */
export function LogPanel({
  runId,
  title,
  lines,
  total,
  dropped,
  live,
  fill = false,
  onClose,
}: {
  runId: string
  title: string
  lines: LogLine[]
  total: number
  dropped: number
  live: boolean
  fill?: boolean // the whole section, for a run with no jobs to pick from
  onClose?: () => void
}) {
  const scrollRef = useRef<HTMLDivElement>(null)
  const [follow, setFollow] = useState(live)

  useEffect(() => {
    if (follow && scrollRef.current) scrollRef.current.scrollTop = scrollRef.current.scrollHeight
  }, [lines, follow])

  const onScroll = () => {
    const el = scrollRef.current
    if (!el || !live) return
    setFollow(el.scrollHeight - el.scrollTop - el.clientHeight < 24)
  }

  return (
    <section
      aria-label="Log"
      className={cn("mt-auto flex flex-col border-t bg-surface-low", fill ? "min-h-0 flex-1" : "h-80 shrink-0")}
    >
      <div className="flex h-8 shrink-0 items-center gap-2 border-b pr-2 pl-3 text-xs text-muted-foreground">
        <span className="truncate font-mono text-foreground">{title}</span>
        <span className="whitespace-nowrap">
          · {lines.length} of {total} lines
        </span>
        <Button
          variant="ghost"
          size="icon-xs"
          className="ml-auto"
          aria-label="Copy these lines"
          title="Copy these lines"
          onClick={() => copyToClipboard(lines.map((line) => line.text).join("\n"))}
        >
          <Copy />
        </Button>
        <Button
          variant="ghost"
          size="icon-xs"
          aria-label="Download the full log"
          title="Download the full log"
          nativeButton={false}
          render={<a href={`/api/v1/runs/${runId}/logs?format=text`} download={`run-${runId}.log`} />}
        >
          <ArrowDownToLine />
        </Button>
        {onClose && (
          <Button variant="outline" size="icon-xs" aria-label="Close log" onClick={onClose}>
            <X />
          </Button>
        )}
      </div>
      <div
        ref={scrollRef}
        onScroll={onScroll}
        className="min-h-0 flex-1 overflow-auto scrollbar-slim mr-4 px-3 py-2.5 font-mono text-xs leading-5"
      >
        {dropped > 0 && (
          // The head of a Snakemake log is where the failure usually is, so a
          // silently shortened buffer would be worse than an unread one.
          <div className="mb-2 border-b pb-2 text-muted-foreground">
            {dropped.toLocaleString()} earlier lines dropped from this view — download the log for the full output.
          </div>
        )}
        {lines.length === 0 ? (
          <div className="text-muted-foreground">No console lines for this yet.</div>
        ) : (
          lines.map((line) => (
            <div key={line.n} className={cn("whitespace-pre-wrap break-words", isErrorLine(line.text) && "text-destructive")}>
              {line.text}
            </div>
          ))
        )}
      </div>
    </section>
  )
}
