/** The geometry layer type: a vector input file as choropleth polygons, points or lines. */
import { z } from "zod"
import {
  radiusFor,
  type Bounds,
  type GeoJsonGeometry,
  type Rgb,
  type SceneShape,
} from "@/components/map"
import {
  MARK_STROKE_PX,
  POINT_MIN_RADIUS_PX,
  geoScale,
  lineWidths,
  nameOf,
  numberProp,
  visibleUnit,
  type Feature,
  type GeometryPayload,
} from "@/features/charts/geo-style"
import { chartPalette, type ChartPalette } from "@/features/charts/palette"
import { parseColor } from "@/lib/registry/colour"
import { chartLoad } from "./chart-query"
import type { BuiltLayer, LayerType } from "./contract"
import { emptyScene, geoWindow, hoverValue, legendScale } from "./geo-parts"
import type { LayerLegend, LegendItem } from "./presentation"
import { fileSource } from "./source"

const POLYGON_OPACITY = 0.75
const POINT_RADIUS_PX = 4
const POINT_MAX_RADIUS_PX = 16
const CHOROPLETH_BORDER_PX = 0.5
const WHITE: Rgb = [255, 255, 255]
const TOTAL = "total"

const filters = z.record(
  z.string(),
  z.union([z.string(), z.number(), z.array(z.union([z.string(), z.number()]))]),
)

export const geometryQuery = z.strictObject({
  bands: z.union([z.number(), z.array(z.number())]).nullish(),
  category: z.string().nullish(),
  credit: z.string().nullish(),
  filters: filters.optional(),
  join: z
    .strictObject({
      aggregate: z.enum(["sum", "mean", "first"]),
      file: z.string(),
      filters: filters.optional(),
      key: z.string().nullish(),
      on: z.string(),
      value: z.string(),
    })
    .nullish(),
  lat: z.string().nullish(),
  lon: z.string().nullish(),
  range: z.tuple([z.number(), z.number()]).nullish(),
  title: z.string().nullish(),
  unit: z.string().nullish(),
  value: z.string().nullish(),
  window: geoWindow.nullish(),
  wkt: z.string().nullish(),
})

export const geometryParams = z.strictObject({
  form: z.enum(["choropleth", "points", "lines"]).default("choropleth"),
  query: geometryQuery.default(() => ({})),
  style: z.record(z.string(), z.unknown()).nullish(),
  echarts: z.record(z.string(), z.unknown()).nullish(),
})
export type GeometryParams = z.output<typeof geometryParams>

function buildGeometry(
  payload: GeometryPayload,
  query: GeometryParams["query"],
  palette: ChartPalette,
): BuiltLayer {
  const { data } = payload
  const unit = visibleUnit(payload.unit)
  const features = data.features as Feature[]
  const values = features.map((feature) => numberProp(feature, data.value))
  const present = values.filter((v): v is number => v !== null)
  const [west, south, east, north] = data.bbox
  const bounds: Bounds = { west, south, east, north }
  const dimension = data.category ?? TOTAL
  const categoryOf = (feature: Feature): string | null =>
    data.category ? String(feature.properties?.[data.category] ?? "") : null
  const item = (category: string): LegendItem => ({
    color: palette.colorFor(category, dimension),
    label: palette.nameFor(category, dimension),
  })

  let shapeOf: (
    feature: Feature,
    value: number | null,
  ) => Omit<SceneShape, "id" | "geometry" | "alpha">
  let legendItems: LayerLegend["scale"] = null
  let hint: string | null = null
  let defaultOpacity = 1

  if (data.geometry === "polygon") {
    defaultOpacity = POLYGON_OPACITY
    if (data.value) {
      const scale = geoScale({
        values: present,
        unit,
        bands: query.bands,
        range: query.range,
      })
      const colorOf = scale.colorOf
      const fillOf = (value: number | null) => {
        const color = value === null ? null : colorOf(value)
        return color === null ? null : parseColor(color)
      }
      legendItems = legendScale(scale, unit)
      const border = parseColor(palette.theme.landBorder)
      shapeOf = (_, value) => ({
        fill: fillOf(value),
        stroke: border,
        widthPx: CHOROPLETH_BORDER_PX,
        radiusPx: 0,
      })
    } else {
      const ink = parseColor(palette.theme.ink)
      shapeOf = () => ({
        fill: null,
        stroke: ink,
        widthPx: MARK_STROKE_PX,
        radiusPx: 0,
      })
    }
  } else if (data.geometry === "point") {
    const largest = values.reduce<number>((m, v) => Math.max(m, Math.abs(v ?? 0)), 0)
    const sized = Boolean(data.value) && largest > 0
    if (data.category) {
      const seen = [...new Set(features.map((f) => categoryOf(f)!))]
      legendItems = { kind: "categories", items: seen.map(item) }
    }
    shapeOf = (feature, value) => ({
      fill: parseColor(palette.colorFor(categoryOf(feature) ?? TOTAL, dimension)),
      stroke: WHITE,
      widthPx: 1,
      radiusPx: sized
        ? Math.max(
            POINT_MIN_RADIUS_PX,
            radiusFor(Math.abs(value ?? 0), largest, POINT_MAX_RADIUS_PX),
          )
        : POINT_RADIUS_PX,
    })
  } else {
    const width = lineWidths(values)
    const stroke = parseColor(palette.colorFor(TOTAL, TOTAL))
    if (data.value) hint = "width by value"
    shapeOf = (_, value) => ({
      fill: null,
      stroke,
      widthPx: width(value),
      radiusPx: 0,
    })
  }

  const shapes: SceneShape[] = features.flatMap((feature, i) =>
    feature.geometry
      ? [
          {
            id: String(i),
            geometry: feature.geometry as GeoJsonGeometry,
            alpha: defaultOpacity,
            ...shapeOf(feature, values[i] ?? null),
          },
        ]
      : [],
  )
  return {
    scene: { ...emptyScene(), shapes },
    bounds,
    legend: { name: data.name, unit, scale: legendItems, hint },
    defaultOpacity,
    hover(pick) {
      if (pick.kind !== "shape") return null
      const i = Number(pick.id)
      const feature = features[i]
      if (!feature) return null
      const category = categoryOf(feature)
      const value = values[i] ?? null
      return {
        kind: "feature",
        name: nameOf(feature, i),
        category: category === null ? null : item(category),
        value: data.value ? hoverValue(value, unit) : null,
      }
    },
  }
}

export const geometryType: LayerType<GeometryParams, GeometryPayload> = {
  id: "geometry",
  label: "Geometry",
  source: fileSource,
  params: geometryParams,
  load: (source, params, ctx) =>
    chartLoad<GeometryPayload>({ type: "geometry", source, params }, ctx),
  build(payload, params, ctx) {
    if (payload.data.kind !== "geometry")
      throw new Error(`geometry layer got a ${payload.data.kind} payload`)
    return buildGeometry(payload, params.query, chartPalette(payload, ctx.isDark))
  },
}
