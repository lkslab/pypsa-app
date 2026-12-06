/** The grid raster layer type: a gridded input file drawn as one coloured raster. */
import { z } from "zod"
import type { Bounds } from "@/components/map"
import {
  categoryColors,
  cellStep,
  formatLonLat,
  geoScale,
  visibleUnit,
  type GridPayload,
} from "@/features/charts/geo-style"
import { chartPalette, type ChartPalette } from "@/features/charts/palette"
import { parseColor } from "@/lib/registry/colour"
import { chartLoad } from "./chart-query"
import type { BuiltLayer, LayerType } from "./contract"
import { emptyScene, geoWindow, hoverValue, legendScale } from "./geo-parts"
import type { LegendItem } from "./presentation"
import { fileSource } from "./source"

const GRID_OPACITY = 0.8

const bands = z.union([z.number(), z.array(z.number())]).nullish()
const range = z.tuple([z.number(), z.number()]).nullish()

export const gridQuery = z.strictObject({
  band: z.number().nullish(),
  bands,
  classes: z
    .array(
      z.strictObject({
        codes: z.array(z.number()),
        color: z.string().nullish(),
        label: z.string(),
      }),
    )
    .nullish(),
  credit: z.string().nullish(),
  range,
  reduce: z
    .record(z.string(), z.union([z.enum(["mean", "sum", "first"]), z.number(), z.string()]))
    .optional(),
  title: z.string().nullish(),
  unit: z.string().nullish(),
  variable: z.string().nullish(),
  window: geoWindow.nullish(),
  x: z.string().nullish(),
  y: z.string().nullish(),
})

export const gridParams = z.strictObject({
  form: z.literal("cells").default("cells"),
  query: gridQuery.default(() => ({})),
  style: z.record(z.string(), z.unknown()).nullish(),
  echarts: z.record(z.string(), z.unknown()).nullish(),
})
export type GridParams = z.output<typeof gridParams>

/** A step in degrees, up to three decimals. */
const degrees = (step: number): string => String(Number(Math.abs(step).toFixed(3)))

function buildGrid(
  payload: GridPayload,
  query: GridParams["query"],
  palette: ChartPalette,
): BuiltLayer {
  const { data } = payload
  const unit = visibleUnit(payload.unit)
  const [west, south, east, north] = data.bbox
  const dx = cellStep(data.x, east - west)
  const dy = cellStep(data.y, north - south)
  const bounds: Bounds = {
    west: Math.min(...data.x) - Math.abs(dx) / 2,
    east: Math.max(...data.x) + Math.abs(dx) / 2,
    south: Math.min(...data.y) - Math.abs(dy) / 2,
    north: Math.max(...data.y) + Math.abs(dy) / 2,
  }
  // Pixel column i is the i-th westmost x, pixel row j the j-th northmost y.
  const columns = data.x.map((_, i) => i).sort((a, b) => data.x[a]! - data.x[b]!)
  const rows = data.y.map((_, j) => j).sort((a, b) => data.y[b]! - data.y[a]!)
  const valueAt = (column: number, row: number): number | null => {
    const value = data.values[rows[row]!]?.[columns[column]!]
    return typeof value === "number" && Number.isFinite(value) ? value : null
  }
  const width = columns.length
  const height = rows.length
  const values: number[] = []
  for (let row = 0; row < height; row++)
    for (let column = 0; column < width; column++) {
      const value = valueAt(column, row)
      if (value !== null) values.push(value)
    }
  const categories = data.categories ?? null
  const classColors = categories ? categoryColors(categories, palette.theme) : []
  const items: LegendItem[] = (categories ?? []).map((category, i) => ({
    color: classColors[i]!,
    label: category.label,
  }))
  const scale = categories
    ? null
    : geoScale({
        values,
        unit,
        bands: query.bands,
        range: query.range,
      })
  const categoryAt = (value: number): LegendItem => {
    const item = items[Math.round(value)]
    if (!item) throw new Error(`class index ${value} has no category`)
    return item
  }
  const colorOf = (value: number): string | null =>
    categories ? categoryAt(value).color : scale!.colorOf(value)
  const pixels = new Uint8ClampedArray(width * height * 4)
  for (let row = 0; row < height; row++)
    for (let column = 0; column < width; column++) {
      const value = valueAt(column, row)
      const color = value === null ? null : colorOf(value)
      const rgb = color === null ? null : parseColor(color)
      if (!rgb) continue
      pixels.set([...rgb, 255], (row * width + column) * 4)
    }
  const hint = `${degrees(dx) === degrees(dy) ? degrees(dx) : `${degrees(dx)}° × ${degrees(dy)}`}° cells${
    data.factor > 1 ? `, coarsened ${data.factor}×` : ""
  }`
  return {
    scene: {
      ...emptyScene(),
      rasters: [{ id: "grid", bounds, width, height, pixels, alpha: GRID_OPACITY }],
    },
    bounds,
    legend: {
      name: data.name,
      unit: categories ? undefined : unit,
      scale: scale ? legendScale(scale, unit) : { kind: "categories", items },
      hint,
    },
    defaultOpacity: GRID_OPACITY,
    hover(pick) {
      if (pick.kind !== "cell") return null
      const value = valueAt(pick.column, pick.row)
      if (value === null) return null
      const lon = data.x[columns[pick.column]!]!
      const lat = data.y[rows[pick.row]!]!
      const category = categories ? categoryAt(value) : null
      return {
        kind: "cell",
        name: data.name,
        where: formatLonLat(lon, lat),
        value: categories ? null : hoverValue(value, unit),
        category,
      }
    },
  }
}

export const gridType: LayerType<GridParams, GridPayload> = {
  id: "grid",
  label: "Grid raster",
  source: fileSource,
  params: gridParams,
  load: (source, params, ctx) => chartLoad<GridPayload>({ type: "grid", source, params }, ctx),
  build(payload, params, ctx) {
    if (payload.data.kind !== "grid")
      throw new Error(`grid layer got a ${payload.data.kind} payload`)
    return buildGrid(payload, params.query, chartPalette(payload, ctx.isDark))
  },
}
