/**
 * The one ECharts instance every chart in the app mounts through, reports'
 * plot and figure nodes among them, assistant-authored figure.json options
 * once the chat renders them. Assistant figures can ask for any series or
 * component ECharts ships, so this loads the full build rather than a
 * curated core bundle. The lazy `import("echarts")` keeps that weight out of
 * the initial page and off any route that never draws a chart. Every option
 * runs through `layoutOption` here, right before `setOption`, so the
 * collision-free grid/legend/dataZoom layout applies identically wherever a
 * chart mounts, chat or report, instead of each caller reserving its own space.
 */
import { useEffect, useRef, useState } from "react"
import type { ECharts, EChartsOption as FullEChartsOption } from "echarts"
import { useIsDark } from "@/stores/theme"
import { HOUSE_DEFAULTS } from "./house-style"
import { layoutOption } from "./layout"
import { loadEcharts, type EchartsModule } from "./load-echarts"
import { detailLabels, overlayGraphSectors } from "./graph-sectors"
import { hoverStateFor, trackHoveredSeries } from "./hover-row"
import { overlaySankeyReturns } from "./sankey-returns"

export type EChartsOption = FullEChartsOption

export function EChart({
  option,
  maps,
  className,
  onInit,
  onOptionSet,
  onError,
  layout = true,
}: {
  option: EChartsOption
  /**
   * Run the option through `layoutOption`'s band layout. A bound stored chart
   * (`bindFigure`) lays out its own bottom legend and passes `false`.
   */
  layout?: boolean
  /**
   * GeoJSON maps the option's geo component names, registered before the
   * option applies. ECharts keeps a registration for the page's lifetime, so
   * a name it already knows (the content hash `bindFigure` gives every map)
   * is left alone.
   */
  maps?: Record<string, unknown>
  className?: string
  /** The live instance, for callers that need to reach past the option (PNG export). */
  onInit?: (chart: ECharts | null) => void
  /**
   * Fired after each `setOption` call actually applies, i.e. once the chart's
   * internal model reflects `option`. Before that, ECharts' own actions
   * (`dispatchAction`) silently no-op, so a tooltip probe or anything else
   * that needs a rendered chart belongs here, never in `onInit`.
   */
  onOptionSet?: (chart: ECharts) => void
  /**
   * `setOption` itself threw on `option` (a sankey with a cycle, a series
   * ECharts cannot lay out). Called with the message instead of letting the
   * throw escape the effect, which would unmount whatever boundary is above
   * the chart, or the whole pane where there is none.
   */
  onError?: (error: string) => void
}) {
  const ref = useRef<HTMLDivElement>(null)
  const chartRef = useRef<ECharts | null>(null)
  const isDark = useIsDark()
  const [echarts, setEcharts] = useState<EchartsModule | null>(null)
  const onInitRef = useRef(onInit)
  onInitRef.current = onInit
  const onOptionSetRef = useRef(onOptionSet)
  onOptionSetRef.current = onOptionSet
  const onErrorRef = useRef(onError)
  onErrorRef.current = onError

  useEffect(() => {
    let cancelled = false
    loadEcharts()
      .then((mod) => {
        if (!cancelled) setEcharts(mod)
      })
      .catch((error: unknown) => {
        if (!cancelled) console.error("Failed to load echarts", error)
      })
    return () => {
      cancelled = true
    }
  }, [])

  useEffect(() => {
    if (!ref.current || !echarts) return
    const chart = echarts.init(ref.current, isDark ? "dark" : undefined)
    chartRef.current = chart
    onInitRef.current?.(chart)
    const observer = new ResizeObserver(() => {
      chart.resize()
      overlaySankeyReturns(chart)
      overlayGraphSectors(chart)
    })
    // a graph's sector regions follow its zoom and pan; a dense graph shows its component labels zoomed in
    chart.on("graphRoam", () => {
      detailLabels(chart)
      overlayGraphSectors(chart)
    })
    observer.observe(ref.current)
    return () => {
      observer.disconnect()
      chart.dispose()
      chartRef.current = null
      onInitRef.current?.(null)
    }
  }, [echarts, isDark])

  useEffect(() => {
    // `echarts` is a dependency too. The chart is created asynchronously (the
    // module loads after mount), so this must also fire the moment it exists,
    // not just when `option`/`isDark` themselves change afterwards.
    const chart = chartRef.current
    if (!chart || !echarts) return
    try {
      for (const [name, geojson] of Object.entries(maps ?? {})) {
        if (!echarts.getMap(name)) echarts.registerMap(name, geojson as Parameters<typeof echarts.registerMap>[1])
      }
      // The screen-reader default sits before the spread so a spec's own `aria` wins.
      chart.setOption({ ...HOUSE_DEFAULTS, aria: { enabled: true }, ...(layout ? layoutOption(option) : option) }, true)
      overlaySankeyReturns(chart)
      overlayGraphSectors(chart)
    } catch (error) {
      onErrorRef.current?.(error instanceof Error ? error.message : String(error))
      return
    }
    onOptionSetRef.current?.(chart)
    // the axis card bolds the row of the series under the pointer
    return trackHoveredSeries(chart, hoverStateFor(option))
  }, [option, maps, isDark, echarts, layout])

  // Nothing to draw into until the module has loaded and the init effect above has run.
  if (!echarts) return null

  return <div ref={ref} className={className ?? "h-full w-full"} />
}
