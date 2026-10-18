import { useEffect, useMemo, useRef, useState } from "react"
import { ArrowDownToLine, Copy, RefreshCw } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Empty, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { Input } from "@/components/ui/input"
import { Switch } from "@/components/ui/switch"
import { Toolbar } from "@/components/shell/Toolbar"
import { useEventSource } from "@/lib/api/sse"
import { copyToClipboard } from "@/lib/clipboard"
import { useSectionState } from "@/stores/tab-context"
import { STREAM_LABEL } from "./log-stream-label"

/** Mounted only while the logs tab is showing, so the stream opens with it. */
export function LogViewer({ runId, cancelling = false }: { runId: string; cancelling?: boolean }) {
  const { lines, status, dropped, reconnect } = useEventSource(`/api/v1/runs/${runId}/logs`)
  // Autoscroll resets to on every time the section mounts, unlike query and
  // wrap, which persist in the tab so a viewer's filter survives a section switch.
  const [autoscroll, setAutoscroll] = useState(true)
  const [{ query, wrap }, setLogsState] = useSectionState("logs", { query: "", wrap: true })
  const setQuery = (v: string) => setLogsState({ query: v })
  const setWrap = (v: boolean) => setLogsState({ wrap: v })
  const scrollRef = useRef<HTMLDivElement>(null)

  // Keep the original line numbers so a filtered view still says where a hit is.
  const shown = useMemo(() => {
    const numbered = lines.map((line, i) => [dropped + i + 1, line] as const)
    if (!query.trim()) return numbered
    const needle = query.toLowerCase()
    return numbered.filter(([, line]) => line.toLowerCase().includes(needle))
  }, [lines, dropped, query])

  useEffect(() => {
    if (autoscroll && scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight
    }
  }, [shown, autoscroll])

  // Reading back through a live log should not fight the tail. Scrolling away
  // pauses autoscroll, returning to the bottom re-arms it.
  const onScroll = () => {
    const el = scrollRef.current
    if (!el) return
    const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 24
    setAutoscroll(atBottom)
  }

  const copyAll = () => copyToClipboard(shown.map(([, line]) => line).join("\n"))

  return (
    <div className="flex h-full flex-col">
      <Toolbar
        end={
          <>
            <label className="flex items-center gap-1.5">
              Wrap
              <Switch checked={wrap} onCheckedChange={setWrap} />
            </label>
            <label className="flex items-center gap-1.5">
              Autoscroll
              <Switch checked={autoscroll} onCheckedChange={setAutoscroll} />
            </label>
            <Button variant="outline" size="xs" onClick={copyAll}>
              <Copy className="size-3" />
              Copy
            </Button>
            <Button
              variant="outline"
              size="xs"
              render={<a href={`/api/v1/runs/${runId}/logs?format=text`} download={`run-${runId}.log`} />}
            >
              <ArrowDownToLine className="size-3" />
              Download
            </Button>
          </>
        }
      >
        <span>
          {cancelling && status === "open" ? "cancelling" : STREAM_LABEL[status]}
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
      </Toolbar>

      {status === "error" && (
        <div className="flex shrink-0 items-center gap-3 border-b border-destructive/40 bg-destructive/10 px-3 py-2 text-xs">
          <span>The log stream stopped. Output since then is missing.</span>
          <Button variant="outline" size="xs" className="ml-auto" onClick={reconnect}>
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
        {dropped > 0 && (
          // The head of a Snakemake log is where the failure usually is, so a
          // silently shortened buffer would be worse than an unread one.
          <div className="mb-2 border-b pb-2 text-muted-foreground">
            {dropped.toLocaleString()} earlier lines dropped from this view — download the log for the
            full output.
          </div>
        )}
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
