/**
 * The session page's Trace tab, showing a turn's span tree indented by depth
 * with a duration bar positioned relative to the turn span's window, and the
 * selected span's detail on the right.
 */
import { useSpanDetail, useSpans } from "@/lib/api/queries"
import type { SpanNode } from "@/lib/api/client"
import { cn } from "@/lib/utils"
import { SpanDetailPanel } from "./SpanDetailPanel"

interface TraceTabProps {
  sessionId: string
  messageId: string | undefined
  selectedSpanId: string | undefined
  onSelectSpan: (spanId: string) => void
}

/** OTel `Status.StatusCode.ERROR` (`store.py`'s `_ERROR_STATUS_CODE`). */
const ERROR_STATUS_CODE = 2

const OPERATION_COLORS: Record<string, string> = {
  invoke_agent: "bg-c1",
  chat: "bg-c2",
  execute_tool: "bg-c3",
}

function operationColor(operation: string | null): string {
  return (operation && OPERATION_COLORS[operation]) || "bg-c5"
}

interface FlatRow {
  span: SpanNode
  depth: number
}

function flatten(nodes: SpanNode[], depth = 0): FlatRow[] {
  return nodes.flatMap((span) => [{ span, depth }, ...flatten(span.children, depth + 1)])
}

export function TraceTab({ sessionId, messageId, selectedSpanId, onSelectSpan }: TraceTabProps) {
  const { data: tree, isPending } = useSpans(sessionId, messageId)
  const { data: detail } = useSpanDetail(selectedSpanId)

  if (!messageId) {
    return <p className="p-4 text-sm text-muted-foreground">No turns yet.</p>
  }
  if (isPending) {
    return <p className="p-4 text-sm text-muted-foreground">Loading trace…</p>
  }
  if (!tree || tree.length === 0) {
    return <p className="p-4 text-sm text-muted-foreground">No spans yet.</p>
  }

  const windowStart = tree[0].start_ns
  const windowNs = Math.max(tree[0].end_ns - windowStart, 1)
  const rows = flatten(tree)

  return (
    <div className="flex h-full min-h-0 flex-col md:flex-row">
      <div className="min-h-0 w-full min-w-0 flex-1 overflow-auto border-b border-border md:w-1/2 md:flex-none md:border-r md:border-b-0">
        {rows.map(({ span, depth }) => {
          const leftPct = ((span.start_ns - windowStart) / windowNs) * 100
          const widthPct = Math.max(((span.end_ns - span.start_ns) / windowNs) * 100, 0.5)
          return (
            <button
              key={span.span_id}
              type="button"
              onClick={() => onSelectSpan(span.span_id)}
              data-selected={span.span_id === selectedSpanId ? "" : undefined}
              style={{ paddingLeft: `${8 + depth * 16}px` }}
              className="flex w-full items-center gap-2 border-b border-border py-1.5 pr-2 text-left hover:bg-muted/50 data-selected:bg-muted"
            >
              {span.status_code === ERROR_STATUS_CODE && (
                <span className="size-1.5 shrink-0 rounded-full bg-destructive" aria-label="span errored" />
              )}
              <span className="min-w-0 flex-1 truncate font-mono text-xs">{span.name}</span>
              <div className="relative h-1.5 w-24 shrink-0 rounded bg-muted">
                <div
                  className={cn("absolute h-1.5 rounded", operationColor(span.operation))}
                  style={{ left: `${leftPct}%`, width: `${widthPct}%` }}
                />
              </div>
              <span className="w-14 shrink-0 text-right text-xs text-muted-foreground">
                {span.duration_ms.toFixed(0)}ms
              </span>
            </button>
          )
        })}
      </div>
      <div className="min-h-0 w-full min-w-0 flex-1 overflow-auto md:w-1/2 md:flex-none">
        {detail ? (
          <SpanDetailPanel detail={detail} />
        ) : (
          <p className="p-4 text-sm text-muted-foreground">Select a span to see its detail.</p>
        )}
      </div>
    </div>
  )
}
