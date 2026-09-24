import { useEffect, useMemo, useRef, useState } from "react"
import { ArrowDownToLine, Copy, RefreshCw } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Empty, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { Input } from "@/components/ui/input"
import { Switch } from "@/components/ui/switch"
import { useEventSource } from "@/lib/api/sse"
import { copyToClipboard } from "@/lib/clipboard"
import { STREAM_LABEL } from "./log-stream-label"

/**
 * Mounted only while the logs tab (or the runs pane) is showing, so the stream
 * opens with it. `compact` drops the toolbar and always follows the tail,
 * for the runs pane's small body rather than the full Logs section.
 */
export function LogViewer({ runId, compact = false }: { runId: string; compact?: boolean }) {
  const { lines, status, dropped, reconnect } = useEventSource(`/api/v1/runs/${runId}/logs`)
  const [autoscroll, setAutoscroll] = useState(true)
  const [wrap, setWrap] = useState(true)
  const [query, setQuery] = useState("")
  const scrollRef = useRef<HTMLDivElement>(null)

  // Keep the original line numbers so a filtered view still says where a hit is.
  const shown = useMemo(() => {
    const numbered = lines.map((line, i) => [i + 1, line] as const)
    if (compact || !query.trim()) return numbered
    const needle = query.toLowerCase()
    return numbered.filter(([, line]) => line.toLowerCase().includes(needle))
  }, [lines, query, compact])

  useEffect(() => {
    if ((compact || autoscroll) && scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight
    }
  }, [shown, autoscroll, compact])

  // Reading back through a live log should not fight the tail. Scrolling away
  // pauses autoscroll; returning to the bottom re-arms it. Compact mode has no
  // toggle for this, it always follows.
  const onScroll = () => {
    if (compact) return
    const el = scrollRef.current
    if (!el) return
    const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 24
    setAutoscroll(atBottom)
  }

  const copyAll = () => copyToClipboard(shown.map(([, line]) => line).join("\n"))

  return (
    <div className="flex h-full flex-col">
      {!compact && (
        <div className="flex shrink-0 flex-wrap items-center gap-x-3 gap-y-1.5 border-b px-3 py-1.5 text-xs text-muted-foreground">
          <span>
            {STREAM_LABEL[status]}
            {" · "}
            {query.trim() ? `${shown.length} of ${lines.length} lines` : `${lines.length} lines`}
          </span>
          <Input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Filter lines…"
            aria-label="Filter log lines"
            className="h-6 w-44 text-xs"
          />
          <label className="flex items-center gap-1.5">
            Wrap
            <Switch checked={wrap} onCheckedChange={setWrap} />
          </label>
          <label className="ml-auto flex items-center gap-1.5">
            Autoscroll
            <Switch checked={autoscroll} onCheckedChange={setAutoscroll} />
          </label>
          <Button variant="outline" size="sm" className="h-6 text-xs" onClick={copyAll}>
            <Copy className="size-3" />
            Copy
          </Button>
          <Button
            variant="outline"
            size="sm"
            className="h-6 text-xs"
            render={<a href={`/api/v1/runs/${runId}/logs?format=text`} download={`run-${runId}.log`} />}
          >
            <ArrowDownToLine className="size-3" />
            Download
          </Button>
        </div>
      )}

      {status === "error" && (
        <div className="flex shrink-0 items-center gap-3 border-b border-destructive/40 bg-destructive/10 px-3 py-2 text-xs">
          <span>The log stream stopped. Output since then is missing.</span>
          <Button variant="outline" size="sm" className="ml-auto h-6 text-xs" onClick={reconnect}>
            <RefreshCw className="size-3" />
            Reconnect
          </Button>
        </div>
      )}

      <div
        ref={scrollRef}
        onScroll={onScroll}
        className="min-h-0 flex-1 overflow-auto bg-surface-low p-3 font-mono text-xs leading-5"
      >
        {dropped > 0 &&
          // The head of a Snakemake log is where the failure usually is, so a
          // silently shortened buffer would be worse than an unread one - even
          // compact, just terser, since the pane is the surface most likely to
          // be watched during a long run.
          (compact ? (
            <div className="mb-2 border-b pb-1 text-2xs text-muted-foreground">
              {dropped.toLocaleString()} earlier lines dropped
            </div>
          ) : (
            <div className="mb-2 border-b pb-2 text-muted-foreground">
              {dropped.toLocaleString()} earlier lines dropped from this view — download the log for
              the full output.
            </div>
          ))}
        {lines.length === 0 ? (
          <Empty className="border-0">
            <EmptyHeader>
              <EmptyTitle>No log output yet.</EmptyTitle>
            </EmptyHeader>
          </Empty>
        ) : shown.length === 0 ? (
          <Empty className="border-0">
            <EmptyHeader>
              <EmptyTitle>No lines match “{query}”.</EmptyTitle>
            </EmptyHeader>
          </Empty>
        ) : (
          // plain render of a 5000-line ring buffer; virtualize if it ever lags
          shown.map(([lineNo, line]) => (
            <div key={lineNo} className={wrap ? "whitespace-pre-wrap break-words" : "whitespace-pre"}>
              {line}
            </div>
          ))
        )}
      </div>
    </div>
  )
}
