/**
 * Draws one inline definition live, recompiled (never refetched) when the slot's bucketed width or the theme changes.
 */
import { useEffect, useMemo, useRef, useState } from "react"
import { EChart, loadEcharts, type ECharts } from "@/components/chart"
import { FillProgress } from "@/components/fill-progress"
import type { ChartDefinition, ChartRenderResponse } from "@/lib/api/types"
import { fileState, useChartRender } from "@/lib/api/queries"
import type { DoorErrorBody } from "@/lib/api/workdir-download"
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

/** Registers a compiled option's payload feature maps before its chart mounts, `ready` at once when it names none. */
function useMaps(maps: Compiled["maps"]): { ready: boolean; error: string | null } {
  const [registered, setRegistered] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  // Keyed on the names, not the array, since every recompile builds a new array for the same maps.
  const signature = maps ? maps.map((m) => m.key).join("|") : null
  const latest = useRef(maps)
  latest.current = maps
  useEffect(() => {
    const current = latest.current
    if (!current || signature === null) return
    let cancelled = false
    loadEcharts()
      .then((echarts) => {
        for (const { key, geojson } of current) echarts.registerMap(key, geojson)
        if (!cancelled) setRegistered(signature)
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(errorText(err))
      })
    return () => {
      cancelled = true
    }
  }, [signature])
  return { ready: signature === null || registered === signature, error }
}

/** What a file's door state says in the frame, with a progress bar while filling. */
function FileState({ state, height }: { state: DoorErrorBody; height: number }) {
  const path = state.path ?? "the file"
  const message: Record<string, string> = {
    filling: `Fetching ${path} to the hub`,
    remote: `${path} is on the compute backend; ask the assistant to fetch it`,
    live: `A run is live; ${path} is not settled`,
    too_large: `${path} is too large to bring to the hub`,
    missing: `${path} not found`,
  }
  return (
    <div
      role="status"
      className="flex flex-col items-center justify-center gap-2 rounded-md border bg-muted/40 p-4 text-center text-sm text-muted-foreground"
      style={{ height: Math.min(height, 240) }}
    >
      <span>{message[state.state] ?? state.detail}</span>
      {state.state === "filling" && (
        <FillProgress done={state.bytes_done} total={state.bytes_total ?? state.size} />
      )}
    </div>
  )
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
  const { ready: basemapReady, error: basemapError } = useBasemap(
    data?.data.kind === "geo" ? data.data.basemap : (compiled?.basemap ?? null),
  )
  const { ready: mapsReady, error: mapsError } = useMaps(compiled?.maps)
  const ready = basemapReady && mapsReady
  const state = fileState(error)

  useEffect(() => {
    onChartRef.current?.(chart, data ?? null)
  }, [chart, data])

  const failure = error
    ? state
      ? null
      : error.message
    : (compileError ?? basemapError ?? mapsError)
  const height = compiled?.height ?? PENDING_HEIGHT
  const loading = !failure && !state && (isPending || !ready)

  return (
    <div ref={ref} className={cn("w-full", className)}>
      {loading && <div className="animate-pulse rounded-md bg-muted" style={{ height }} />}
      {state && <FileState state={state} height={height} />}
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
          <EChart option={compiled.option} afterRender={compiled.afterRender} onInit={setChart} />
        </div>
      )}
      {!failure && <ChartNotes notes={data?.notes} />}
    </div>
  )
}
