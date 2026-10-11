/**
 * Draws one stored chart live: fetches `GET /charts/{id}`, binds the spec's
 * theme-neutral option for the current theme and the container's width
 * (colours, display names, the bottom legend's rows) and mounts `EChart`.
 * A refusal (the recipe cannot draw these networks or params) shows the
 * server's own detail instead of a canvas. Frame chrome (title, caption)
 * belongs to the caller.
 */
import { useEffect, useMemo, useRef, useState } from "react"
import { bindFigure, EChart, loadEcharts, type BoundFigure, type ECharts, type EChartsOption } from "@/components/chart"
import type { ChartResponse } from "@/lib/api/client"
import { cn } from "@/lib/utils"
import { useIsDark } from "@/stores/theme"
import { chartStyle } from "./chart-style"
import { useChart } from "./queries"

function useWidth() {
  const ref = useRef<HTMLDivElement>(null)
  const [width, setWidth] = useState<number | undefined>()
  useEffect(() => {
    const el = ref.current
    if (!el || typeof ResizeObserver === "undefined") return
    const observer = new ResizeObserver(([entry]) => {
      const next = Math.round(entry?.contentRect.width ?? 0)
      if (next > 0) setWidth(next)
    })
    observer.observe(el)
    return () => observer.disconnect()
  }, [])
  return [ref, width] as const
}

/** Registers the bound figure's basemaps before the chart sets its option. */
function useMapsRegistered(maps: BoundFigure["maps"] | undefined): boolean {
  const names = maps ? Object.keys(maps).join(",") : ""
  const [registered, setRegistered] = useState("")
  useEffect(() => {
    if (!maps || !names) return
    let cancelled = false
    void loadEcharts().then((echarts) => {
      for (const [name, geojson] of Object.entries(maps)) {
        echarts.registerMap(name, geojson as Parameters<typeof echarts.registerMap>[1])
      }
      if (!cancelled) setRegistered(names)
    })
    return () => {
      cancelled = true
    }
  }, [maps, names])
  return names === "" || registered === names
}

export function ChartView({
  chartId,
  className,
  onChart,
}: {
  chartId: string
  className?: string
  /** The live instance, its bound option and the response, as they change. */
  onChart?: (chart: ECharts | null, option: EChartsOption | null, response: ChartResponse | undefined) => void
}) {
  const { data, error, isPending } = useChart(chartId)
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
  const mapsReady = useMapsRegistered(bound?.maps)

  const option = bound?.option ?? null
  useEffect(() => {
    onChart?.(chart, option, data)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chart, option, data])

  const failure = error ? error.message : bindError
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
        <div style={{ height }}>
          <EChart option={option} layout={false} onInit={setChart} />
        </div>
      )}
    </div>
  )
}
