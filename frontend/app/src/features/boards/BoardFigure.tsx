/** One figure on a board: title, gist, origin line, an Adjust slot and the chart with its pill. */
import { useState, type ReactNode } from "react"
import type { ECharts } from "@/components/chart"
import { CHART_PILL_HOVER_REVEAL_CLASSES, ChartPill, ChartView } from "@/features/charts"
import type { BoardFigure as Figure, ChartRenderResponse } from "@/lib/api/types"
import { cn } from "@/lib/utils"

const ORIGIN_LABEL: Record<Figure["origin"], string> = {
  catalogue: "From the catalogue",
  asked: "Asked for in chat",
  adjusted: "Adjusted in chat",
  added: "Added to the map",
}

export function BoardFigure({
  projectId,
  version,
  figure,
  ringed,
  adjust,
  extra,
  mapActions,
  onRemove,
}: {
  projectId: string
  version: string
  figure: Figure
  ringed: boolean
  /** Where the Adjust button goes. */
  adjust?: ReactNode
  /** Fills the pill's extra slot once the chart has rendered. */
  extra?: (payload: ChartRenderResponse) => ReactNode
  /** Fills the pill's map-actions slot once the chart has rendered. */
  mapActions?: (payload: ChartRenderResponse) => ReactNode
  /** Absent for a viewer: the pill then has no Delete. */
  onRemove?: () => void
}) {
  const [chart, setChart] = useState<ECharts | null>(null)
  const [payload, setPayload] = useState<ChartRenderResponse | null>(null)

  return (
    <section
      id={`board-${figure.entry_id}`}
      className={cn(
        "scroll-mt-4 rounded-lg p-2 transition-shadow",
        ringed && "ring-2 ring-primary",
      )}
    >
      <header className="mb-2 flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h3 className="text-sm font-medium text-foreground">{figure.title}</h3>
          {figure.gist && <p className="text-sm text-muted-foreground">{figure.gist}</p>}
          <p className="text-xs text-muted-foreground">{ORIGIN_LABEL[figure.origin]}</p>
        </div>
        {adjust}
      </header>
      <div className="group/chart relative w-full">
        <ChartPill
          inRow={false}
          widthValue="full"
          onWidth={() => {}}
          actions={{
            chart,
            payload,
            title: figure.title,
            extra: payload && extra ? extra(payload) : null,
            mapActions: payload && mapActions ? mapActions(payload) : null,
            edit: onRemove && { onDelete: onRemove },
          }}
          className={CHART_PILL_HOVER_REVEAL_CLASSES}
        />
        <ChartView
          projectId={projectId}
          definition={figure.definition}
          version={version}
          onChart={(c, res) => {
            setChart(c)
            setPayload(res)
          }}
        />
      </div>
    </section>
  )
}
