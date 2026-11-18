/**
 * Draws one inline definition live, recompiled (never refetched) when the slot's bucketed width or the theme changes.
 */
import { useEffect, useMemo, useRef, useState } from "react"
import { EChart, type ECharts } from "@/components/chart"
import type { ChartDefinition, ChartRenderResponse } from "@/lib/api/types"
import { useChartRender } from "@/lib/api/queries"
import { cn } from "@/lib/utils"
import { useIsDark } from "@/lib/theme"
import { ensureBasemap } from "./basemaps"
import { ChartNotes } from "./ChartNotes"
import { compileChart, type Compiled } from "./compilers"
import { useSlotWidth } from "./slot-size"
import { chartStyle } from "./style"

/** The slot's height while nothing has been compiled yet. */
const PENDING_HEIGHT = 360

const errorText = (error: unknown) => (error instanceof Error ? error.message : String(error))

/** Registers the basemap a geo payload names before its chart mounts; `ready` at once for a payload naming none. */
function useBasemap(id: string | null): { ready: boolean; error: string | null } {
  const [registered, setRegistered] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    if (!id) return
    let cancelled = false
    ensureBasemap(id)
      .then(() => {
        if (!cancelled) setRegistered(id)
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(errorText(err))
      })
    return () => {
      cancelled = true
    }
  }, [id])
  return { ready: id === null || registered === id, error }
}

export function ChartView({
  projectId,
  definition,
  className,
  onChart,
  version,
}: {
  projectId: string | undefined
  definition: ChartDefinition | null
  className?: string
  /** The live instance and the payload it draws, as they change. */
  onChart?: (chart: ECharts | null, payload: ChartRenderResponse | null) => void
  /** Keys the render on the record's version, so the figure redraws when the record is rewritten. */
  version?: string
}) {
  const { data, error, isPending } = useChartRender(
    projectId,
    definition,
    { throwOnError: false },
    version,
  )
  const isDark = useIsDark()
  const [ref, width] = useSlotWidth()
  const [chart, setChart] = useState<ECharts | null>(null)
  const onChartRef = useRef(onChart)
  onChartRef.current = onChart

  const { compiled, compileError } = useMemo<{
    compiled: Compiled | null
    compileError: string | null
  }>(() => {
    if (!data || width === undefined) return { compiled: null, compileError: null }
    try {
      return {
        compiled: compileChart(data, { width, isDark, style: chartStyle(data, isDark) }),
        compileError: null,
      }
    } catch (err) {
      return { compiled: null, compileError: errorText(err) }
    }
  }, [data, isDark, width])
  const { ready, error: basemapError } = useBasemap(
    data?.data.kind === "geo" ? data.data.basemap : null,
  )

  useEffect(() => {
    onChartRef.current?.(chart, data ?? null)
  }, [chart, data])

  const failure = error ? error.message : (compileError ?? basemapError)
  const height = compiled?.height ?? PENDING_HEIGHT
  const loading = !failure && (isPending || !ready)

  return (
    <div ref={ref} className={cn("w-full", className)}>
      {loading && <div className="animate-pulse rounded-md bg-muted" style={{ height }} />}
      {failure && (
        <div
          role="alert"
          className="flex items-center justify-center rounded-md border border-destructive/30 bg-destructive/5 p-4 text-center text-sm text-destructive"
          style={{ height: Math.min(height, 240) }}
        >
          {failure}
        </div>
      )}
      {!failure && compiled && ready && (
        <div style={{ height }}>
          <EChart option={compiled.option} onInit={setChart} />
        </div>
      )}
      {!failure && <ChartNotes notes={data?.notes} />}
    </div>
  )
}
