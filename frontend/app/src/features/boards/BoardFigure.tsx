/**
 * One chart on a board (lkslab/pypsa-app#495, #496), after the
 * `ChatChart` template: a title row with the entry's title, gist and where it
 * came from, two always-visible actions (the labelled "Send to project
 * report" button and the "Adjust" icon), and the chart below with the view-only `ChartPill` whose Delete
 * takes the entry off the board. The first time the figure scrolls into view
 * the decision log hears of it, once per page life.
 */
import { useEffect, useRef, useState } from "react"
import { NotebookText } from "lucide-react"
import { DateTime } from "@/components/date-time"
import { Button } from "@/components/ui/button"
import type { ECharts, EChartsOption } from "@/components/chart"
import type { BoardEntry, ChartOrigin, ChartRenderResponse } from "@/lib/api/client"
import { postSeen, useDeleteBoardEntry, useSendToReport } from "@/lib/api/queries"
import type { BoardScope } from "@/lib/board-scope"
import { cn } from "@/lib/utils"
import { ChartView } from "@/features/charts"
import { CHART_PILL_HOVER_REVEAL_CLASSES, ChartPill } from "@/features/reports"
import { AdjustPrompt } from "./AdjustPrompt"
import { boardFigureId } from "./board-text"

const ORIGIN_LABEL: Record<ChartOrigin, string> = {
  seeded: "Picked at import",
  asked: "Asked for in chat",
  ranked: "Suggested by the assistant",
  adjusted: "Adjusted in chat",
}

/** Reports the first time the element is on screen; a no-op where IntersectionObserver is missing. */
function useViewedOnce<T extends Element>(onViewed: () => void) {
  const ref = useRef<T>(null)
  const onViewedRef = useRef(onViewed)
  onViewedRef.current = onViewed
  useEffect(() => {
    const el = ref.current
    if (!el || typeof IntersectionObserver === "undefined") return
    const observer = new IntersectionObserver((entries) => {
      if (!entries.some((e) => e.isIntersecting)) return
      onViewedRef.current()
      observer.disconnect()
    })
    observer.observe(el)
    return () => observer.disconnect()
  }, [])
  return ref
}

export function BoardFigure({
  projectId,
  scope,
  board,
  entry,
  focused,
  onAdjust,
}: {
  projectId: string
  scope: BoardScope
  /** What the board belongs to, by name (a network, a run), for the Adjust message. */
  board: string
  entry: BoardEntry
  /** Briefly ringed after a focus request scrolled to it. */
  focused?: boolean
  onAdjust: (message: string) => void
}) {
  const [chart, setChart] = useState<ECharts | null>(null)
  const [option, setOption] = useState<EChartsOption | null>(null)
  const [response, setResponse] = useState<ChartRenderResponse | undefined>()
  const send = useSendToReport(projectId, scope)
  const remove = useDeleteBoardEntry(projectId, scope)
  const ref = useViewedOnce<HTMLElement>(() => postSeen(projectId, entry.id, "viewed"))
  const sent = !!entry.sent_to_report_at
  const titleId = `${boardFigureId(entry.id)}-title`

  return (
    <section
      ref={ref}
      id={boardFigureId(entry.id)}
      aria-labelledby={titleId}
      className={cn("flex flex-col gap-3 rounded-md", focused && "ring-2 ring-primary ring-offset-8 ring-offset-editor")}
    >
      <div className="flex items-start justify-between gap-4">
        <div className="flex min-w-0 flex-col gap-1">
          <h2 id={titleId} className="text-sm font-medium">
            {entry.title}
          </h2>
          {entry.gist && <p className="text-sm text-muted-foreground">{entry.gist}</p>}
          <p className="text-xs text-muted-foreground">
            {ORIGIN_LABEL[entry.origin]}
            {sent && (
              <>
                {" · "}Sent to the project report <DateTime value={entry.sent_to_report_at} variant="relative" />
              </>
            )}
          </p>
        </div>
        <div className="flex shrink-0 items-center gap-1">
          <Button
            variant="outline"
            size="sm"
            aria-disabled={sent || undefined}
            disabled={send.isPending}
            onClick={() => {
              if (sent) return
              send.mutate(entry.id)
              postSeen(projectId, entry.id, "sent")
            }}
          >
            <NotebookText data-icon="inline-start" />
            {sent ? "In the project report" : "Send to project report"}
          </Button>
          <AdjustPrompt
            title={entry.title}
            board={board}
            entryId={entry.id}
            onSubmit={(message) => {
              postSeen(projectId, entry.id, "adjusted")
              onAdjust(message)
            }}
          />
        </div>
      </div>
      <div className="group/chart relative w-full">
        <ChartPill
          inRow={false}
          widthValue="full"
          onWidth={() => {}}
          actions={{
            chart,
            option,
            data: response?.spec.data ?? null,
            title: entry.title || "chart",
            edit: { onDelete: () => remove.mutate(entry.id) },
          }}
          className={CHART_PILL_HOVER_REVEAL_CLASSES}
        />
        <ChartView
          projectId={projectId}
          definition={entry.definition}
          onChart={(c, opt, res) => {
            setChart(c)
            setOption(opt)
            setResponse(res)
          }}
        />
      </div>
    </section>
  )
}
