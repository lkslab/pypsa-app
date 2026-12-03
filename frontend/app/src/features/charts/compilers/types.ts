/** What every compiler takes and returns, and the payload narrowed per data kind. */
import type { BarSeriesOption, ECharts, EChartsOption, LineSeriesOption } from "echarts"
import type { Schemas } from "@/lib/api/types"
import type { GeoJson } from "../basemaps"
import type { ChartPayload } from "../geo-style"
import type { ChartPalette } from "../palette"
import type { CartesianAxis } from "./axes"

export interface CompileOptions {
  /** The chart's width in px: what the legend rows and the graph layout are counted against. */
  width: number
  /** A height to lay out into (fullscreen); absent, the data and the legend give the natural one. */
  height?: number
  isDark: boolean
  palette: ChartPalette
}

/** Runs after every `setOption` and resize with the live chart, returns the dispose that undoes what it subscribed. */
export type AfterRender = (chart: ECharts) => () => void

export interface Compiled {
  option: EChartsOption
  /** The slot height in px: `options.height` when given, else the chart's own plus its legend rows. */
  height: number
  /** Maps to register with ECharts under these keys before `setOption`, the frame and the features the option names. */
  maps?: { key: string; geojson: GeoJson }[]
  /** A bundled basemap (a `BASEMAPS` id) the option frames on, registered by the consumer before `setOption`. */
  basemap?: string
  /** Post-render wiring the option cannot express (event subscriptions), called after each `setOption` and `resize()`. */
  afterRender?: AfterRender
}

export type { ChartPayload }

export type ChartData = Schemas["ChartData"]
export type TableData = Schemas["TableData"]
/** The wire encoding, plus the label orders the style pre-pass computes for `xLabels` and `seriesGroups`. */
export type Encoding = Schemas["Encoding"] & { x_order?: string[]; series_order?: string[] }
export type ReferenceLine = Schemas["ReferenceLine"]

/** The payload with its `data` narrowed to one kind. */
export type PayloadOf<K extends ChartData["kind"]> = Omit<ChartPayload, "data"> & {
  data: Extract<ChartData, { kind: K }>
}
export type GridData = Schemas["GridData"]
export type GeometryData = Schemas["GeometryData"]
export type TablePayload = PayloadOf<"table">

export type Compiler<K extends ChartData["kind"]> = (
  payload: PayloadOf<K>,
  options: CompileOptions,
) => Compiled

export type CartesianSeries = BarSeriesOption | LineSeriesOption

/** One cartesian panel: what a facet places on its own grid, and what a single chart frames with a grid, legend and tooltip. */
export interface Panel {
  xAxis: CartesianAxis
  yAxis: CartesianAxis
  series: CartesianSeries[]
  /** The raw series ids the legend lists; empty without a series dimension. */
  legend: string[]
}
