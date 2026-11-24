/** What every compiler takes and returns, and the payload narrowed per data kind. */
import type { BarSeriesOption, EChartsOption, LineSeriesOption } from "echarts"
import type { ChartRenderResponse, Schemas } from "@/lib/api/types"
import type { GeoJson } from "../basemaps"
import type { ChartStyle } from "../style"
import type { CartesianAxis } from "./axes"

export interface CompileOptions {
  /** The chart's width in px: what the legend rows and the graph layout are counted against. */
  width: number
  /** A height to lay out into (fullscreen); absent, the data and the legend give the natural one. */
  height?: number
  isDark: boolean
  style: ChartStyle
}

export interface Compiled {
  option: EChartsOption
  /** The slot height in px: `options.height` when given, else the chart's own plus its legend rows. */
  height: number
  /** Maps to register with ECharts under these keys before `setOption`, the frame and the features the option names. */
  maps?: { key: string; geojson: GeoJson }[]
  /** A bundled basemap (a `BASEMAPS` id) the option frames on, registered by the consumer before `setOption`. */
  basemap?: string
}

export type ChartPayload = Pick<
  ChartRenderResponse,
  "definition" | "data" | "unit" | "notes" | "carriers" | "networks" | "lint" | "credit"
> &
  Partial<Pick<ChartRenderResponse, "reference" | "ordinal">>

export type ChartData = Schemas["ChartData"]
export type TableData = Schemas["TableData"]
export type Encoding = Schemas["Encoding"]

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
