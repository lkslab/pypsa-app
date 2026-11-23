/** Vector input files: polygons as a choropleth or outline, points as scatter, lines as polylines, over a map frame. */
import type { LinesSeriesOption, MapSeriesOption, ScatterSeriesOption, SeriesOption } from "echarts"
import { radiusFor } from "@/components/map"
import { clampHeight } from "./axes"
import { CAPACITY_MAX_RADIUS_PX } from "./capacity-map"
import { houseLegend } from "./legend"
import {
  boundingCoords,
  featureCollection,
  frameMap,
  geoComponent,
  layoutBox,
  valueScale,
  visibleUnit,
} from "./maps"
import { applyTheme, INK } from "./theme"
import { escapeHtml, formatValue, itemTooltip, numberAt } from "./tooltip"
import type { Compiled, Compiler, GeometryData } from "./types"

const HEIGHT = 480
/** The smallest radius a point is drawn with. */
export const POINT_MIN_RADIUS_PX = 3
const POINT_PX = 8
const MIN_WIDTH = 1
const MAX_WIDTH = 6
const PLAIN_WIDTH = 2
const TOTAL = "total"

export type Feature = {
  properties?: Record<string, unknown>
  geometry?: { type?: string; coordinates?: unknown }
}

const featuresOf = (data: GeometryData): Feature[] => data.features as Feature[]

/** A feature's `name` property, else `#index`. */
export function nameOf(feature: Feature, index: number): string {
  const name = feature.properties?.name
  return typeof name === "string" || typeof name === "number" ? String(name) : `#${index}`
}

/** A finite numeric property of a feature, else null. */
export function numberProp(feature: Feature, property: string | null | undefined): number | null {
  const raw = property ? feature.properties?.[property] : undefined
  return typeof raw === "number" && Number.isFinite(raw) ? raw : null
}

/** The features with a name every one of them can be matched by. */
function named(features: Feature[]): Feature[] {
  return features.map((feature, i) => ({
    ...feature,
    properties: { ...feature.properties, name: nameOf(feature, i) },
  }))
}

type Pt = [number, number]

const isPt = (c: unknown): c is Pt =>
  Array.isArray(c) && typeof c[0] === "number" && typeof c[1] === "number"

/** One point per Point, one per part of a MultiPoint. */
function pointsOf(feature: Feature): Pt[] {
  const c = feature.geometry?.coordinates
  if (feature.geometry?.type === "MultiPoint") {
    return Array.isArray(c) ? c.filter(isPt).map(([x, y]): Pt => [x, y]) : []
  }
  return isPt(c) ? [[c[0], c[1]]] : []
}

/** One polyline per LineString, one per part of a MultiLineString. */
function linesOf(feature: Feature): Pt[][] {
  const c = feature.geometry?.coordinates
  if (!Array.isArray(c)) return []
  return (feature.geometry?.type === "MultiLineString" ? c : [c]) as Pt[][]
}

/** Line width in px by value: linear from 1 to 6 across the values, 2 for a missing value or a single level. */
export function lineWidths(values: (number | null)[]): (value: number | null) => number {
  const present = values.filter((v): v is number => v !== null)
  const low = present.length ? present.reduce((a, b) => Math.min(a, b)) : 0
  const high = present.length ? present.reduce((a, b) => Math.max(a, b)) : 0
  return (value) =>
    value === null || high === low
      ? PLAIN_WIDTH
      : MIN_WIDTH + ((value - low) / (high - low)) * (MAX_WIDTH - MIN_WIDTH)
}

const unitOf = (payload: { unit?: string | null }) => visibleUnit(payload.unit)

export const compileGeometry: Compiler<"geometry"> = (payload, options) => {
  const { data, definition } = payload
  const { style } = options
  const unit = unitOf(payload)
  const query = definition.source === "geometry" ? definition.query : null
  const features = named(featuresOf(data))
  const { map: frame, maps: frameMaps, basemap } = frameMap(data)
  const maps: NonNullable<Compiled["maps"]> = [
    ...(frameMaps ?? []),
    { key: data.key, geojson: featureCollection(features) },
  ]
  const tooltipName = (name: string) => escapeHtml(name)
  let series: SeriesOption[]
  let extra: Record<string, unknown> = {}
  let reserve = 0
  let pad = 0

  if (data.geometry === "polygon") {
    const outline = {
      areaColor: "transparent",
      borderColor: style.theme.ink,
      borderWidth: INK.mark,
    }
    const rows = features.flatMap((feature, i) => {
      const value = numberProp(feature, data.value)
      return value === null ? [] : [{ name: nameOf(feature, i), value }]
    })
    const scale = data.value
      ? valueScale({
          values: rows.map((row) => row.value),
          unit,
          bands: query?.bands,
          range: query?.range,
          theme: style.theme,
        })
      : null
    reserve = scale?.reserve ?? 0
    const layer: MapSeriesOption = {
      type: "map",
      map: data.key,
      roam: false,
      boundingCoords: boundingCoords(data.bbox),
      ...layoutBox(reserve),
      data: rows,
      label: { show: false },
      emphasis: { disabled: true },
      select: { disabled: true },
      itemStyle: scale
        ? { areaColor: "transparent", borderColor: style.theme.landBorder, borderWidth: 0.5 }
        : outline,
    }
    series = [layer]
    if (scale) extra = { visualMap: scale.visualMap }
    extra.tooltip = itemTooltip(
      (p) => `${tooltipName(p.name)} ${formatValue(numberAt(p, 0), unit)}`,
      style.theme,
    )
  } else if (data.geometry === "point") {
    const located = features.flatMap((feature) => {
      return pointsOf(feature).map((at) => ({ feature, at }))
    })
    const values = located.map(({ feature }) => numberProp(feature, data.value) ?? 0)
    const largest = values.reduce((m, v) => Math.max(m, Math.abs(v)), 0)
    const categories = data.category
      ? [
          ...new Set(
            located.map(({ feature }) => String(feature.properties?.[data.category!] ?? "")),
          ),
        ]
      : [TOTAL]
    const size = (value: unknown): number => {
      const v = Array.isArray(value) ? Number(value[2]) : 0
      if (!data.value || !(largest > 0)) return POINT_PX
      return (
        2 * Math.max(POINT_MIN_RADIUS_PX, radiusFor(Math.abs(v), largest, CAPACITY_MAX_RADIUS_PX))
      )
    }
    const legendBlock = data.category
      ? houseLegend(categories, (c) => style.nameFor(c, data.category!), options.width, style.theme)
      : undefined
    reserve = legendBlock?.height ?? 0
    const radius = values.reduce(
      (m, v) => Math.max(m, size([0, 0, v]) / 2),
      data.value && largest > 0 ? 0 : POINT_PX / 2,
    )
    pad = Math.ceil(radius + INK.mark)
    series = categories.map((category): ScatterSeriesOption => ({
      type: "scatter",
      name: category,
      coordinateSystem: "geo",
      symbolSize: size,
      itemStyle: {
        color: style.colorFor(category, data.category ?? TOTAL),
        borderColor: style.theme.ink,
        borderWidth: INK.mark,
      },
      emphasis: { disabled: true },
      data: located.flatMap(({ feature, at }, i) =>
        !data.category || String(feature.properties?.[data.category] ?? "") === category
          ? [{ name: nameOf(feature, i), value: [at[0], at[1], values[i]!] }]
          : [],
      ),
    }))
    extra.tooltip = itemTooltip((p) => {
      const value = data.value ? ` ${formatValue(numberAt(p, 2), unit)}` : ""
      return `${tooltipName(p.name)}${value}`
    }, style.theme)
    if (legendBlock?.legend)
      extra.legend = {
        ...legendBlock.legend,
        left: 8,
        bottom: 8,
        backgroundColor: style.theme.surface,
      }
  } else {
    const values = features.map((feature) => numberProp(feature, data.value))
    const width = lineWidths(values)
    const layer: LinesSeriesOption = {
      type: "lines",
      coordinateSystem: "geo",
      polyline: true,
      silent: false,
      emphasis: { disabled: true },
      lineStyle: { color: style.colorFor(TOTAL, TOTAL), opacity: 0.9 },
      data: features.flatMap((feature, i) =>
        linesOf(feature).map((coords) => ({
          name: nameOf(feature, i),
          coords,
          value: values[i] ?? undefined,
          lineStyle: { width: width(values[i] ?? null) },
        })),
      ),
    }
    series = [layer]
    pad = Math.ceil(Math.max(0, ...values.map((v) => width(v))) / 2)
    extra.tooltip = itemTooltip((p) => {
      const value = numberAt(p, 0)
      return `${tooltipName(p.name)}${value === null ? "" : ` ${formatValue(value, unit)}`}`
    }, style.theme)
  }

  const option = applyTheme(
    { geo: geoComponent(data, frame, style.theme, reserve, pad), ...extra, series },
    style.theme,
  )
  return { option, height: options.height ?? clampHeight(HEIGHT) + reserve, maps, basemap }
}
