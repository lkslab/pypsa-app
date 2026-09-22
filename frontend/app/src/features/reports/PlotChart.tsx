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
 */
import { useEffect, useMemo, useState } from "react"
import type { PlotRenderResponse } from "@/lib/api/client"
import { useNetwork } from "@/lib/api/queries"
import { EChart, type ECharts, type EChartsOption } from "@/components/chart"
import { useCarrierColors } from "@/lib/registry/carriers"
import { bindPlotOption } from "./bind-option"
import { chartHeight, type WidthClass } from "./chart-heights"
import { ChartFrame, type ChartFrameAttrs, type ChartFrameDefaults } from "./ChartFrame"
import { usePlotRender } from "./plot-render"

export function PlotChart({
  kind,
  networkId,
  params,
  frame,
  width,
  stacked,
  selected,
  editable,
  onFrameChange,
  onChart,
}: {
  kind: string
  networkId: string
  params: Record<string, string>
  frame: ChartFrameAttrs
  width: WidthClass
  stacked: boolean
  selected: boolean
  editable: boolean
  onFrameChange?: (patch: Partial<ChartFrameAttrs>) => void
  onChart?: (chart: ECharts | null, option: EChartsOption | null, data: PlotRenderResponse | undefined) => void
}) {
  const { data: network } = useNetwork(networkId || undefined)
  const { colorFor } = useCarrierColors(networkId || undefined)
  const [chart, setChart] = useState<ECharts | null>(null)
  const height = chartHeight(width, stacked)

  const render = usePlotRender({ kind, networkId, params })

  // Tiptap re-renders every position-tracked node view on each editor
  // update (typing anywhere in the document, not just this node), so
  // rebuilding the bound option inline in JSX would re-clone and re-colour
  // every chart's option on every keystroke. `bindPlotOption` only needs to
  // run again when the fetched data or the colour lookup actually changes.
  const boundOption = useMemo(
    () => (render.status === "ok" && render.data ? bindPlotOption(render.data.option, colorFor) : null),
    [render.status, render.data, colorFor],
  )

  const networkName = network?.name || network?.filename || "network"
  const frameDefaults = render.status === "ok" ? render.data?.frame_defaults : undefined
  const defaults: ChartFrameDefaults = frameDefaults
    ? {
        title: frameDefaults.title,
        subtitle: frameDefaults.subtitle,
        unit: frameDefaults.unit,
        source: frameDefaults.unit ? `${networkName} — ${frameDefaults.unit}` : networkName,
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
      {render.status === "loading" && <div className="animate-pulse rounded-md bg-muted" style={{ height }} />}
      {render.status === "error" && (
        <div
          className="flex items-center justify-center rounded-md border border-destructive/30 bg-destructive/5 p-4 text-center text-sm text-destructive"
          style={{ height }}
        >
          {render.error}
        </div>
      )}
      {render.status === "ok" && boundOption && (
        <div style={{ height }}>
          <EChart option={boundOption} onInit={setChart} />
        </div>
      )}
    </ChartFrame>
  )
}
