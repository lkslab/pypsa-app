import { useEffect, useRef } from "react"
import { ArrowDownToLine, Copy, XIcon } from "lucide-react"
import { Button } from "@/components/ui/button"
import { copyToClipboard } from "@/lib/clipboard"
import { cn } from "@/lib/utils"
import { jobLogHref } from "./jobs-model"
import type { TaggedLine } from "./timeline-model"

interface LogPanelProps {
  runId: string
  title: string
  lines: TaggedLine[]
  total: number
  live: boolean
  dropped: number
  streamLabel: string | null
  jobLogPath?: string | null
  onClose(): void
}

/** The console log for one scope, opened on demand under the timeline. */
export function LogPanel({
  runId,
  title,
  lines,
  total,
  live,
  dropped,
  streamLabel,
  jobLogPath,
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
          {jobLogPath && (
            <Button
              variant="link"
              size="xs"
              render={<a href={jobLogHref(runId, jobLogPath)} target="_blank" rel="noopener" />}
            >
              Open job log
            </Button>
          )}
          <Button
            variant="outline"
            size="xs"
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
            aria-label="Download"
            title="Download"
            render={
              <a href={`/api/v1/runs/${runId}/logs?format=text`} download={`run-${runId}.log`} />
            }
          >
            <ArrowDownToLine className="size-3" />
            <span className="hidden md:inline">Download</span>
          </Button>
          <Button variant="outline" size="icon-xs" aria-label="Close log" onClick={onClose}>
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
          lines.map((l) => (
            <div key={l.n} className={cn(l.error && "text-destructive")}>
              {l.text}
            </div>
          ))
        )}
      </div>
    </div>
  )
}
