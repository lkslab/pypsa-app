/**
 * The frame plus canvas for a project figure bundle: `figure.json` bound through `bindFigure`,
 * framed by the same `ChartFrame` a plot chart uses. `meta.json`'s title/subtitle/caption/source
 * back whatever a directive attr leaves blank, the source line falling further back to the
 * bundle's first network's own name, then the literal `"custom"` for a bundle that names none.
 * Carrier colours come from that same first network (`useCarrierColors`), the hash palette for a
 * `"custom"` bundle. `FigureNodeView` wraps this with the Tiptap plumbing (node attrs, the pill,
 * `updateAttributes`) and its own id/project placeholders, Task 10's chat figure part mounts the
 * same component read-only.
 *
 * `onChart` fires whenever the live chart instance, its bound option, or the raw spec changes,
 * the same contract `PlotChart`'s own `onChart` carries.
 */
import { useEffect, useMemo, useState, type ReactNode } from "react"
import { ApiError } from "@/lib/api/client"
import {
  bindFigure,
  EChart,
  useContainerWidth,
  type ECharts,
  type EChartsOption,
  type FigureSpec,
  type FigureStyle,
} from "@/components/chart"
import { useNetwork, useProjectFigure, useProjectFigureMeta } from "@/lib/api/queries"
import { useCarrierColors } from "@/lib/registry/carriers"
import { cn } from "@/lib/utils"
import { chartHeight, type WidthClass } from "./chart-heights"
import { ChartFrame, type ChartFrameAttrs, type ChartFrameDefaults } from "./ChartFrame"

/** The frame's error/empty slot, in either of its two tones, `error` for
 * something actually wrong (load failed), `muted` for the merely-not-there
 * 404 placeholder. Shared with `PlotChart`'s own render-error slot and
 * `FigureNodeView`'s id/project checks, which render the same tones for a
 * directive-level problem this component never sees. */
export function Placeholder({
  height,
  tone,
  children,
}: {
  height: number
  tone: "error" | "muted"
  children: ReactNode
}) {
  return (
    <div
      className={cn(
        "flex items-center justify-center rounded-md p-4 text-center text-sm",
        tone === "error"
          ? "border border-destructive/30 bg-destructive/5 text-destructive"
          : "border border-dashed border-border bg-muted/30 text-muted-foreground",
      )}
      style={{ height }}
    >
      {children}
    </div>
  )
}

export function FigureChart({
  projectId,
  figureId,
  frame,
  width,
  stacked,
  selected,
  editable,
  onFrameChange,
  onChart,
}: {
  projectId: string
  figureId: string
  frame: ChartFrameAttrs
  width: WidthClass
  stacked: boolean
  selected: boolean
  editable: boolean
  onFrameChange?: (patch: Partial<ChartFrameAttrs>) => void
  onChart?: (chart: ECharts | null, option: EChartsOption | null, data: FigureSpec | undefined) => void
}) {
  const [chart, setChart] = useState<ECharts | null>(null)
  const [slotRef, slotWidth] = useContainerWidth()

  const query = useProjectFigure(projectId, figureId)
  const metaQuery = useProjectFigureMeta(projectId, figureId)
  const meta = metaQuery.data

  const spec = query.data as FigureSpec | undefined
  const notFound = query.isError && query.error instanceof ApiError && query.error.status === 404

  // A bundle names either a list of network ids or the literal "custom", only the former has a
  // network whose own name the source line and carrier colours can fall back to.
  const firstNetworkId = Array.isArray(meta?.networks) ? meta.networks[0] : undefined
  const { colorFor } = useCarrierColors(firstNetworkId)
  const { data: network } = useNetwork(firstNetworkId)
  const networkName = network?.name || network?.filename

  // `figure.json` is served verbatim, unvalidated until phase 3 writes (and validates) the
  // bundle for real. `bindFigure` can throw on a shape it doesn't recognize (an unresolvable
  // dataset id), caught here rather than left to escape the bare `useMemo`, which would
  // white-screen the whole tab instead of showing the frame's own error slot.
  const style = useMemo<FigureStyle>(() => ({ colorFor, nameFor: (name) => name }), [colorFor])
  const { option: boundOption, bindError, legendExtra } = useMemo<{
    option: EChartsOption | null
    bindError: string | null
    legendExtra: number
  }>(() => {
    if (!spec) return { option: null, bindError: null, legendExtra: 0 }
    try {
      const bound = bindFigure(spec, style, { width: slotWidth })
      return { option: bound.option, bindError: null, legendExtra: bound.legendHeight }
    } catch (err) {
      return { option: null, bindError: err instanceof Error ? err.message : String(err), legendExtra: 0 }
    }
  }, [spec, style, slotWidth])
  // A bundle that declares its own height (every template figure does: a
  // sankey grows with its node count, a bar chart with its categories) draws
  // at it, the way the chat's session figure card does; only a bundle without
  // one takes the report's fixed height for its width class. Plus the rows the
  // bottom legend wraps into either way.
  const ownHeight = typeof spec?.height === "number" ? spec.height : null
  const height = (ownHeight ?? chartHeight(width, stacked)) + legendExtra
  // A non-404 meta.json failure is folded into the same slot figure.json's own failure uses,
  // rather than silently rendering with empty defaults, a 404 there is not one (a bundle
  // created before phase 3 wrote meta.json for real, same non-retried "definitive none" as
  // figure.json's own 404).
  const metaFailed = metaQuery.isError && !(metaQuery.error instanceof ApiError && metaQuery.error.status === 404)
  const loadFailed = (query.isError && !notFound) || metaFailed || !!bindError

  const defaults: ChartFrameDefaults = {
    title: meta?.title ?? null,
    subtitle: meta?.subtitle ?? null,
    caption: meta?.caption ?? null,
    // "custom" only once the bundle itself says so, never a placeholder for a network name
    // that just hasn't loaded yet (or 404ed). ChartFrame renders nothing for a null source.
    source: meta?.source ?? (meta?.networks === "custom" ? "custom" : (networkName ?? null)),
  }

  useEffect(() => {
    onChart?.(chart, boundOption, spec)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chart, boundOption, spec])

  return (
    <ChartFrame
      frame={frame}
      defaults={defaults}
      selected={selected}
      editable={editable}
      onFrameChange={(patch) => onFrameChange?.(patch)}
    >
      {query.isPending && <div className="animate-pulse rounded-md bg-muted" style={{ height }} />}
      {notFound && <Placeholder height={height} tone="muted">This figure is unavailable.</Placeholder>}
      {loadFailed && <Placeholder height={height} tone="error">Could not load this figure.</Placeholder>}
      {!loadFailed && boundOption && (
        <div ref={slotRef} style={{ height }}>
          <EChart option={boundOption} onInit={setChart} />
        </div>
      )}
    </ChartFrame>
  )
}
