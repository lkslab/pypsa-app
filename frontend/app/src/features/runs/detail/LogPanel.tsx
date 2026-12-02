import { useEffect, useRef } from "react"
import { ArrowDownToLine, Copy, XIcon } from "lucide-react"
import { Button } from "@/components/ui/button"
import { copyToClipboard } from "@/lib/clipboard"
import { cn } from "@/lib/utils"
import type { TaggedLine } from "./timeline-model"

interface LogPanelProps {
  runId: string
  title: string
  lines: TaggedLine[]
  total: number
  live: boolean
  dropped: number
  streamLabel: string | null
  pickedJob?: number | null
  onClose(): void
}

/** The console in the bottom panel; the gutter marks the picked job's lines. */
export function LogPanel({
  runId,
  title,
  lines,
  total,
  live,
  dropped,
  streamLabel,
  pickedJob,
  onClose,
}: LogPanelProps) {
  const scrollRef = useRef<HTMLDivElement>(null)
  const following = useRef(true)

  // Scrolling more than 24px up stops following the tail, returning to the bottom resumes it.
  const onScroll = () => {
    const el = scrollRef.current
    if (!el) return
    following.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24
  }

  // Opening on a picked job puts its first marked line in view, once per job.
  const scrolledFor = useRef<number | null>(null)
  useEffect(() => {
    if (pickedJob == null) {
      scrolledFor.current = null
      return
    }
    const el = scrollRef.current
    const first = el?.querySelector<HTMLElement>('[data-picked="true"]')
    if (!el || !first || scrolledFor.current === pickedJob) return
    scrolledFor.current = pickedJob
    following.current = false
    el.scrollTop = Math.max(0, first.offsetTop - 8)
  }, [lines, pickedJob])

  useEffect(() => {
    if (live && following.current && scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight
    }
  }, [lines, live])

  return (
    <div className="flex h-full min-h-0 flex-col border-t bg-surface-low">
      <div className="flex shrink-0 items-center gap-3 border-b px-3 py-1 text-xs">
        <span className="min-w-0 max-w-3/5 shrink-0 truncate font-medium">{title}</span>
        <span className="min-w-0 truncate whitespace-nowrap text-muted-foreground">
          {streamLabel && `${streamLabel} · `}
          {lines.length} of {total} lines
        </span>
        <div className="ml-auto flex shrink-0 items-center gap-2">
          <Button
            variant="outline"
            size="xs"
            className="max-md:min-h-11 max-md:min-w-11"
            aria-label="Copy"
            title="Copy"
            onClick={() => copyToClipboard(lines.map((l) => l.text).join("\n"))}
          >
            <Copy className="size-3" />
            <span className="hidden md:inline">Copy</span>
          </Button>
          <Button
            variant="outline"
            size="xs"
            className="max-md:min-h-11 max-md:min-w-11"
            aria-label="Download"
            title="Download"
            render={
              <a href={`/api/v1/runs/${runId}/logs?format=text`} download={`run-${runId}.log`} />
            }
          >
            <ArrowDownToLine className="size-3" />
            <span className="hidden md:inline">Download</span>
          </Button>
          <Button
            variant="outline"
            size="icon-xs"
            className="max-md:size-11"
            aria-label="Close log"
            onClick={onClose}
          >
            <XIcon className="size-3" />
          </Button>
        </div>
      </div>
      <div
        ref={scrollRef}
        onScroll={onScroll}
        className="scrollbar-slim min-h-0 flex-1 overflow-auto whitespace-pre mr-3 py-2 pr-6 pl-3 font-mono text-xs leading-5"
      >
        {dropped > 0 && (
          // The head of a Snakemake log is where the failure usually is.
          <div className="mb-2 whitespace-normal border-b pb-2 text-muted-foreground">
            {dropped.toLocaleString()} earlier lines dropped from this view — download the log for
            the full output.
          </div>
        )}
        {lines.length === 0 ? (
          <div className="text-muted-foreground">
            {total === 0 ? "No log output yet." : "No lines for this scope."}
          </div>
        ) : (
          lines.map((l) => {
            const picked = pickedJob != null && l.job === pickedJob
            return (
              <div
                key={l.n}
                data-line=""
                data-picked={picked ? "true" : undefined}
                className={cn("flex", l.error && "text-destructive")}
              >
                <span
                  aria-hidden
                  className={cn("mr-2 w-0.5 shrink-0 self-stretch", picked && "bg-primary")}
                />
                <span>{l.text}</span>
              </div>
            )
          })
        )}
      </div>
    </div>
  )
}
