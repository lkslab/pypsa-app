/** Draws one inline definition live; a refusal shows the server's detail, and frame chrome belongs to the caller. */
import { useEffect, useMemo, useRef, useState } from "react"
import { bindFigure, EChart, loadEcharts, type BoundFigure, type ECharts, type EChartsOption } from "@/components/chart"
import type { ChartRenderResponse } from "@/lib/api/client"
import { cn } from "@/lib/utils"
import { useIsDark } from "@/stores/theme"
import { ChartNotes } from "./ChartNotes"
import { chartStyle } from "./chart-style"
import type { ChartDefinition } from "./definition"
import { useChartRender } from "./queries"

/** Width steps in px: a drag-resize re-binds the figure per step, not per pixel. */
const WIDTH_BUCKET = 32

function useWidth() {
  const ref = useRef<HTMLDivElement>(null)
  const [width, setWidth] = useState<number | undefined>()
  useEffect(() => {
    const el = ref.current
    if (!el || typeof ResizeObserver === "undefined") return
    const observer = new ResizeObserver(([entry]) => {
      const next = Math.round((entry?.contentRect.width ?? 0) / WIDTH_BUCKET) * WIDTH_BUCKET
      if (next > 0) setWidth(next)
    })
    observer.observe(el)
    return () => observer.disconnect()
  }, [])
  return [ref, width] as const
}

/** Registers the bound figure's basemaps before the chart sets its option. */
function useMapsRegistered(maps: BoundFigure["maps"] | undefined): { ready: boolean; error: string | null } {
  const names = maps ? Object.keys(maps).join(",") : ""
  const [registered, setRegistered] = useState("")
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    if (!maps || !names) return
    let cancelled = false
    loadEcharts()
      .then((echarts) => {
        for (const [name, geojson] of Object.entries(maps)) {
          echarts.registerMap(name, geojson as Parameters<typeof echarts.registerMap>[1])
        }
        if (!cancelled) setRegistered(names)
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : String(err))
      })
    return () => {
      cancelled = true
    }
  }, [maps, names])
  return { ready: names === "" || registered === names, error }
}

/** Whether the figure zooms and pans (the conversion graph), so its area needs a visible frame. */
function roams(option: EChartsOption): boolean {
  const series = Array.isArray(option.series) ? option.series : option.series ? [option.series] : []
  return series.some((s) => (s as { roam?: unknown }).roam === true || (s as { roam?: unknown }).roam === "move")
}

export function ChartView({
  projectId,
  definition,
  className,
  onChart,
}: {
  projectId: string | undefined
  definition: ChartDefinition | null
  className?: string
  /** The live instance, its bound option and the response, as they change. */
  onChart?: (chart: ECharts | null, option: EChartsOption | null, response: ChartRenderResponse | undefined) => void
}) {
  const { data, error, isPending } = useChartRender(projectId, definition)
  const isDark = useIsDark()
  const [ref, width] = useWidth()
  const [chart, setChart] = useState<ECharts | null>(null)

  const { bound, bindError } = useMemo<{ bound: BoundFigure | null; bindError: string | null }>(() => {
    if (!data) return { bound: null, bindError: null }
    try {
      return { bound: bindFigure(data.spec, chartStyle(data, isDark), { width }), bindError: null }
    } catch (err) {
      return { bound: null, bindError: err instanceof Error ? err.message : String(err) }
    }
  }, [data, isDark, width])
  const { ready: mapsReady, error: mapsError } = useMapsRegistered(bound?.maps)

  const option = bound?.option ?? null
  useEffect(() => {
    onChart?.(chart, option, data)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chart, option, data])

  const failure = error ? error.message : (bindError ?? mapsError)
  const height = bound?.height ?? data?.spec.height ?? 360

  return (
    <div ref={ref} className={cn("w-full", className)}>
      {isPending && !failure && <div className="animate-pulse rounded-md bg-muted" style={{ height }} />}
      {failure && (
        <div
          role="alert"
          className="flex items-center justify-center rounded-md border border-destructive/30 bg-destructive/5 p-4 text-center text-sm text-destructive"
          style={{ height: Math.min(height, 240) }}
        >
          {failure}
        </div>
      )}
      {!failure && option && mapsReady && (
        <div
          style={{ height }}
          className={cn(roams(option) && "overflow-hidden rounded-lg border border-border bg-muted/40")}
        >
          <EChart option={option} layout={false} onInit={setChart} />
        </div>
      )}
      {!failure && <ChartNotes notes={data?.spec.notes} />}
    </div>
  )
}
