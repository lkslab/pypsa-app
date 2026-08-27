/**
 * One block, rendered. The portable piece of the report: it takes a network id
 * and a block and needs nothing else, so the same renderer serves the document,
 * a fullscreen dialog, and later a pinned panel over the map.
 *
 * No card chrome. A block is its title, its content, and the space around it;
 * the controls only appear when the pointer is on it, so a report reads as a
 * document rather than as a dashboard of framed widgets.
 */
import { lazy, Suspense, useMemo, useRef, useState } from "react"
import { Code, Image as ImageIcon, Maximize2, Pencil, RefreshCw } from "lucide-react"
import type { ECharts } from "echarts/core"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog"
import { Spinner } from "@/components/ui/spinner"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { formatNumber } from "@/lib/format"
import { useCarrierColors } from "@/lib/registry/carriers"
import { cn } from "@/lib/utils"
import { EChart } from "./EChart"
import { blockTitle, type Block as BlockModel, type ChartBlock, type KpiBlock, type TextBlock } from "./blocks"
import { aggregate, buildOption, engineOf, useStatQuery, usePlotQuery } from "./data"
import { downloadEChartPng, downloadPlotlyPng } from "./export"
import { renderMarkdown } from "./markdown"

const PlotlyChart = lazy(() => import("./PlotlyChart"))

export interface BlockActions {
  onEdit?: () => void
  /** Put the caret on this block's fence, wherever the text of it lives. */
  onSource?: () => void
}

interface Props extends BlockActions {
  networkIds: string[]
  block: BlockModel
}

export function Block({ networkIds, block, ...actions }: Props) {
  if (block.type === "kpi") return <KpiTile networkIds={networkIds} block={block} {...actions} />
  if (block.type === "text") return <TextContent block={block} />
  return <ChartContent networkIds={networkIds} block={block} {...actions} />
}

/** Hover-revealed controls. Focus keeps them visible, so they are reachable by keyboard. */
function BlockToolbar({
  children,
  className,
}: {
  children: React.ReactNode
  className?: string
}) {
  return (
    <div
      className={cn(
        "flex items-center gap-0.5 opacity-0 transition-opacity",
        "group-hover/block:opacity-100 focus-within:opacity-100 print:hidden",
        className,
      )}
    >
      {children}
    </div>
  )
}

function ToolbarButton({
  label,
  onClick,
  children,
}: {
  label: string
  onClick: () => void
  children: React.ReactNode
}) {
  return (
    <Tooltip>
      <TooltipTrigger
        render={
          <Button variant="ghost" size="icon-xs" aria-label={label} onClick={onClick} />
        }
      >
        {children}
      </TooltipTrigger>
      <TooltipContent>{label}</TooltipContent>
    </Tooltip>
  )
}

/** A detached report has nothing to compute from, which is a state, not an error. */
function NoNetworks() {
  return (
    <p className="flex h-full items-center justify-center px-4 text-center text-xs text-muted-foreground">
      Attach a network to see this.
    </p>
  )
}

/** Attached but the statistic is empty: usually an unsolved network with no results. */
function NoData() {
  return (
    <p className="flex h-full items-center justify-center px-4 text-center text-xs text-muted-foreground">
      No results for this statistic. The network may not be solved yet.
    </p>
  )
}

function ChartContent({
  networkIds,
  block,
  onEdit,
  onSource,
}: BlockActions & { networkIds: string[]; block: ChartBlock }) {
  // Carriers are the primary network's; a comparison report colours by its first.
  const { colorFor } = useCarrierColors(networkIds[0])
  const [fullscreen, setFullscreen] = useState(false)
  const chartRef = useRef<ECharts | null>(null)
  const plotRef = useRef<HTMLElement | null>(null)

  const isEcharts = engineOf(block.viz) === "echarts"
  const stat = useStatQuery(networkIds, block, isEcharts)
  const plot = usePlotQuery(networkIds, block, !isEcharts)
  const active = isEcharts ? stat : plot

  const option = useMemo(
    () => (isEcharts && stat.data ? buildOption(stat.data, block.viz, colorFor) : null),
    [isEcharts, stat.data, block.viz, colorFor],
  )

  const title = blockTitle(block)

  // Attached but the result is empty (e.g. an unsolved network) yields a valid
  // shape with no series/traces, which would otherwise render as blank axes.
  const isEmpty = isEcharts
    ? !!stat.data && stat.data.series.length === 0
    : !!plot.data && (plot.data.data?.length ?? 0) === 0

  const body = (
    <>
      {!networkIds.length ? (
        <NoNetworks />
      ) : active.isLoading ? (
        <Spinner />
      ) : active.error ? (
        <p className="flex h-full items-center justify-center px-4 text-center text-xs text-destructive">
          {active.error instanceof Error ? active.error.message : String(active.error)}
        </p>
      ) : isEmpty ? (
        <NoData />
      ) : !isEcharts && plot.data ? (
        <Suspense fallback={<Spinner />}>
          <PlotlyChart figure={plot.data} onInit={(el) => (plotRef.current = el)} />
        </Suspense>
      ) : option ? (
        <EChart option={option} onInit={(chart) => (chartRef.current = chart)} />
      ) : null}
    </>
  )

  const exportPng = () => {
    if (isEcharts && chartRef.current) downloadEChartPng(chartRef.current, title)
    else if (plotRef.current) void downloadPlotlyPng(plotRef.current, title)
  }

  return (
    <figure className="group/block flex min-w-0 flex-col gap-2" data-block={block.id}>
      <figcaption className="flex min-h-6 items-start gap-2">
        <h3 className="min-w-0 flex-1 text-sm leading-6 font-medium tracking-tight">{title}</h3>
        <BlockToolbar>
          <ToolbarButton label="Refresh" onClick={() => void active.refetch()}>
            <RefreshCw />
          </ToolbarButton>
          {onEdit && (
            <ToolbarButton label="Edit block" onClick={onEdit}>
              <Pencil />
            </ToolbarButton>
          )}
          {onSource && (
            <ToolbarButton label="Edit source" onClick={onSource}>
              <Code />
            </ToolbarButton>
          )}
          <ToolbarButton label="Download PNG" onClick={exportPng}>
            <ImageIcon />
          </ToolbarButton>
          <ToolbarButton label="Fullscreen" onClick={() => setFullscreen(true)}>
            <Maximize2 />
          </ToolbarButton>
        </BlockToolbar>
      </figcaption>

      {/* One chart instance at a time, so fullscreen empties the block's own slot
          rather than mounting a second copy of the same chart. */}
      <div className={cn("min-h-0", block.width === 1 ? "h-88" : "h-72")}>
        {fullscreen ? null : body}
      </div>

      <Dialog open={fullscreen} onOpenChange={setFullscreen}>
        <DialogContent className="flex h-[85vh] flex-col sm:max-w-[85vw]">
          <DialogTitle>{title}</DialogTitle>
          <div className="min-h-0 flex-1">{fullscreen && body}</div>
        </DialogContent>
      </Dialog>
    </figure>
  )
}

/**
 * A number and what it is. Mono, tabular, and large, because a metric tile is
 * where the report states a magnitude outright rather than narrating it.
 */
function KpiTile({
  networkIds,
  block,
  onEdit,
  onSource,
}: BlockActions & { networkIds: string[]; block: KpiBlock }) {
  const { data, isLoading, error } = useStatQuery(networkIds, block)
  const value = data ? aggregate(data, block.agg) : null

  return (
    <div className="group/block flex flex-col gap-1 border-l border-border pl-4" data-block={block.id}>
      <div className="flex items-start gap-1">
        <span className="min-w-0 flex-1 truncate font-mono text-[0.6875rem] tracking-wide text-muted-foreground uppercase">
          {block.title}
        </span>
        <BlockToolbar>
          {onEdit && (
            <ToolbarButton label="Edit metric" onClick={onEdit}>
              <Pencil />
            </ToolbarButton>
          )}
          {onSource && (
            <ToolbarButton label="Edit source" onClick={onSource}>
              <Code />
            </ToolbarButton>
          )}
        </BlockToolbar>
      </div>
      <div className="flex items-baseline gap-1.5">
        <span className="font-mono text-2xl leading-tight tabular-nums">
          {!networkIds.length ? "—" : isLoading ? "…" : error ? "—" : formatNumber(value)}
        </span>
        {block.unit && !error && (
          <span className="font-mono text-xs text-muted-foreground">{block.unit}</span>
        )}
      </div>
      {error && (
        <span className="text-[0.6875rem] text-destructive">
          {error instanceof Error ? error.message : "Unavailable"}
        </span>
      )}
    </div>
  )
}

/** Narration, rendered. Prose is written in the editor, where the text is the truth. */
function TextContent({ block }: { block: TextBlock }) {
  return (
    <div className="group/block flex items-start gap-2" data-block={block.id}>
      <div className="min-w-0 flex-1 space-y-3 text-sm leading-relaxed">
        {renderMarkdown(block.text)}
      </div>
    </div>
  )
}
