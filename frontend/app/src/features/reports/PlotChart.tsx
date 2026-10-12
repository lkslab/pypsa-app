/**
 * The frame plus canvas for a plot registry chart: `usePlotRender`'s batched fetch,
 * `bindPlotOption` for the coloured option, `ChartFrame` for the editorial chrome around
 * it. `PlotNodeView` wraps this with the Tiptap plumbing (node attrs, the pill, `updateAttributes`),
 * Task 10's chat plot part mounts the same component read-only, so a plot renders through
 * exactly one code path everywhere it shows up. Needs a `PlotDataProvider` ancestor, the same
 * one `PlotNodeView` already required.
 *
 * `onChart` fires whenever the live chart instance, its bound option, or the raw render data
 * changes, a caller building a pill (PNG export, Fullscreen, the params popover's "last known
 * chart type") reads its own state off of it rather than reaching back into this component.
 *
 * A known kind with no network yet shows a muted "Choose a network" placeholder instead of
 * `usePlotRender`'s own directed error, that state isn't wrong, it just hasn't been picked.
 */
import { useEffect, useMemo, useState } from "react"
import type { PlotRender } from "@/lib/api/client"
import { useProjectNetwork } from "@/lib/api/queries"
import { useTabStore } from "@/stores/tabs"
import { EChart, type ECharts, type EChartsOption } from "@/components/chart"
import { useCarrierColors } from "@/lib/registry/carriers"
import { isNetworkPath } from "@/lib/network-path"
import { cn } from "@/lib/utils"
import { bindPlotOption } from "./bind-option"
import { CHART_ASPECT_CLASSES, chartHeight, type WidthClass } from "./chart-heights"
import { ChartFrame, type ChartFrameAttrs, type ChartFrameDefaults } from "./ChartFrame"
import { Placeholder } from "./FigureChart"
import { usePlotRender } from "./plot-render"

export function PlotChart({
  kind,
  network,
  params,
  frame,
  width,
  stacked,
  selected,
  editable,
  sizing,
  onFrameChange,
  onChart,
}: {
  kind: string
  /** The network's project-relative record path. */
  network: string
  params: Record<string, string>
  frame: ChartFrameAttrs
  width: WidthClass
  stacked: boolean
  selected: boolean
  editable: boolean
  /** `"aspect"` sizes the canvas and placeholders off `CHART_ASPECT_CLASSES`
   * instead of `chartHeight(width, stacked)`, `width`/`stacked` are then
   * ignored for height. */
  sizing?: "aspect"
  onFrameChange?: (patch: Partial<ChartFrameAttrs>) => void
  onChart?: (chart: ECharts | null, option: EChartsOption | null, data: PlotRender | undefined) => void
}) {
  const projectId = useTabStore((s) => s.activeProjectId) ?? undefined
  // An invalid path would only earn a 4xx, so no request goes out for it.
  const validNetwork = isNetworkPath(network) ? network : undefined
  const entry = useProjectNetwork(projectId, validNetwork)
  const { colorFor } = useCarrierColors(projectId, validNetwork)
  const [chart, setChart] = useState<ECharts | null>(null)
  const height = sizing === "aspect" ? "aspect" : chartHeight(width, stacked)

  const render = usePlotRender({ kind, projectId: projectId ?? "", network, params })
  // A kind with no network yet (freshly inserted, or an attr the reader
  // cleared) is not an error, it just needs a pick, so it gets its own
  // muted placeholder instead of `usePlotRender`'s directed error message.
  // `usePlotRender` already never fires the render request for it (`valid`
  // gates on a non-empty `network`).
  const needsNetwork = !!kind && !network

  // Tiptap re-renders every position-tracked node view on each editor
  // update (typing anywhere in the document, not just this node), so
  // rebuilding the bound option inline in JSX would re-clone and re-colour
  // every chart's option on every keystroke. `bindPlotOption` only needs to
  // run again when the fetched data or the colour lookup actually changes.
  const boundOption = useMemo(
    () => (render.status === "ok" && render.data ? bindPlotOption(render.data.option, colorFor) : null),
    [render.status, render.data, colorFor],
  )

  const networkName = entry?.name || "network"
  const frameDefaults = render.status === "ok" ? render.data?.frame_defaults : undefined
  const defaults: ChartFrameDefaults = frameDefaults
    ? {
        title: frameDefaults.title,
        subtitle: frameDefaults.subtitle,
        unit: frameDefaults.unit,
        source: networkName,
      }
    : {}

  useEffect(() => {
    onChart?.(chart, boundOption, render.status === "ok" ? render.data : undefined)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chart, boundOption, render.status, render.data])

  return (
    <ChartFrame
      frame={frame}
      defaults={defaults}
      selected={selected}
      editable={editable}
      onFrameChange={(patch) => onFrameChange?.(patch)}
    >
      {needsNetwork && (
        <Placeholder height={height} tone="muted">
          Choose a network
        </Placeholder>
      )}
      {!needsNetwork && render.status === "loading" && (
        <div
          className={cn("animate-pulse rounded-md bg-muted", height === "aspect" && CHART_ASPECT_CLASSES)}
          style={height === "aspect" ? undefined : { height }}
        />
      )}
      {!needsNetwork && render.status === "error" && (
        <Placeholder height={height} tone="error">
          {render.error}
        </Placeholder>
      )}
      {!needsNetwork && render.status === "ok" && boundOption && (
        <div
          className={cn(height === "aspect" && CHART_ASPECT_CLASSES)}
          style={height === "aspect" ? undefined : { height }}
        >
          <EChart option={boundOption} onInit={setChart} />
        </div>
      )}
    </ChartFrame>
  )
}
