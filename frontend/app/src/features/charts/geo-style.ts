/** What the ECharts compilers and the map scene share for geo figures, with no renderer import. */
import { colorRamp, radiusFor } from "@/components/map"
import type { ChartRenderResponse } from "@/lib/api/types"
import type { ChartTheme } from "@/lib/registry/chart-tokens"
import { mix } from "@/lib/registry/colour"
import { formatQuantity } from "./format"

export type Bbox = [west: number, south: number, east: number, north: number]

/** The render response fields a compiler reads, defined here so the compilers and the map scene share one list. */
export type ChartPayload = Pick<
  ChartRenderResponse,
  "definition" | "data" | "unit" | "notes" | "carriers" | "networks" | "lint" | "credit"
> &
  Partial<Pick<ChartRenderResponse, "reference" | "ordinal">>

type DataOf<K extends string> = Extract<ChartRenderResponse["data"], { kind: K }>
type PayloadOfKind<K extends string> = Omit<ChartPayload, "data"> & { data: DataOf<K> }

export type GridPayload = PayloadOfKind<"grid">
export type GeometryPayload = PayloadOfKind<"geometry">
export type GeoPayload = PayloadOfKind<"geo">

/** Stroke width in px of an ink mark. */
export const MARK_STROKE_PX = 1.15
/** The smallest radius a point is drawn with. */
export const POINT_MIN_RADIUS_PX = 3
export const PIE_MIN_RADIUS_PX = 6
export const PIE_MAX_RADIUS_PX = 28

const MIN_WIDTH = 1
const MAX_WIDTH = 6
const PLAIN_WIDTH = 2
const MIN_PAD_LON = 1.5
const MIN_PAD_LAT = 1
const PAD_SHARE = 0.15

export interface GeoScaleSpec {
  values: number[]
  unit: string | null | undefined
  bands?: number | number[] | null
  range?: [number, number] | null
}

export type BandPiece = {
  lt?: number
  gt?: number
  min?: number
  max?: number
  color: string
  label: string
}

export type ScaleLegend =
  | { kind: "ramp"; gradient: string; low: number; high: number }
  | { kind: "bands"; pieces: { color: string; label: string }[] }

export interface GeoScale {
  kind: "ramp" | "bands"
  low: number
  high: number
  unit: string | undefined
  colors: string[]
  /** The legend pieces with open-ended ends; null for a ramp. */
  pieces: BandPiece[] | null
  /** The colour the scale gives `value`; null where it draws nothing (outside a set range). */
  colorOf(value: number): string | null
  legend: ScaleLegend
}

/** The unit as shown: nothing for CF's dimensionless `1` or an empty one. */
export function visibleUnit(unit: string | null | undefined): string | undefined {
  const trimmed = unit?.trim()
  return trimmed && trimmed !== "1" ? trimmed : undefined
}

export function geoScale(spec: GeoScaleSpec): GeoScale {
  const { values, bands, range } = spec
  const unit = visibleUnit(spec.unit)
  let low = range ? range[0] : values.length ? values.reduce((a, b) => Math.min(a, b)) : 0
  let high = range ? range[1] : values.length ? values.reduce((a, b) => Math.max(a, b)) : 0
  const diverging = low < 0 && high > 0
  if (diverging && !range) {
    const bound = Math.max(-low, high)
    low = -bound
    high = bound
  }
  const name = diverging ? "rdbu" : "viridis"
  if (bands !== undefined && bands !== null) {
    const edges = Array.isArray(bands)
      ? bands
      : Array.from({ length: bands + 1 }, (_, i) =>
          i === bands ? high : low + ((high - low) * i) / bands,
        )
    const colors = colorRamp(name, edges.length - 1)
    const banded = colors.map((color, i) => ({
      min: edges[i]!,
      max: edges[i + 1]!,
      color,
      label: `${formatQuantity(edges[i]!, unit)} – ${formatQuantity(edges[i + 1]!, unit)}`,
    }))
    // Open-ended end pieces keep values beyond the edges on the end colours, not a renderer's out-of-range grey.
    const pieces: BandPiece[] =
      banded.length > 0
        ? [
            { lt: edges[0]!, color: colors[0]!, label: `< ${formatQuantity(edges[0]!, unit)}` },
            ...banded,
            {
              gt: edges[edges.length - 1]!,
              color: colors[colors.length - 1]!,
              label: `> ${formatQuantity(edges[edges.length - 1]!, unit)}`,
            },
          ]
        : banded
    return {
      kind: "bands",
      low,
      high,
      unit,
      colors,
      pieces,
      colorOf: (value) => {
        const hit = pieces.find((piece) =>
          piece.lt !== undefined
            ? value < piece.lt
            : piece.gt !== undefined
              ? value > piece.gt
              : value >= piece.min! && value <= piece.max!,
        )
        return hit?.color ?? colors[colors.length - 1] ?? ""
      },
      legend: {
        kind: "bands",
        pieces: pieces.map(({ color, label }) => ({ color, label })),
      },
    }
  }
  const colors = colorRamp(name, 16)
  return {
    kind: "ramp",
    low,
    high,
    unit,
    colors,
    pieces: null,
    colorOf: (value) => {
      if (range && (value < low || value > high)) return null
      const t = high === low ? 0.5 : Math.min(1, Math.max(0, (value - low) / (high - low)))
      const at = t * (colors.length - 1)
      const i = Math.min(colors.length - 2, Math.floor(at))
      return mix(colors[i]!, colors[i + 1]!, at - i)
    },
    legend: {
      kind: "ramp",
      gradient: `linear-gradient(to right, ${colors.join(", ")})`,
      low,
      high,
    },
  }
}

/** Each class's colour: its own, else the theme's categorical palette by class index. */
export function categoryColors(
  categories: readonly { color?: string | null }[],
  theme: Pick<ChartTheme, "categorical">,
): string[] {
  const palette = theme.categorical
  return categories.map((category, i) => category.color ?? palette[i % palette.length]!)
}

/** The distance between neighbouring coordinates, the bbox span for a lone one. */
export function cellStep(coords: number[], span: number): number {
  return coords.length > 1 ? (coords[coords.length - 1]! - coords[0]!) / (coords.length - 1) : span
}

export type Feature = {
  properties?: Record<string, unknown>
  geometry?: { type?: string; coordinates?: unknown }
}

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

/** A pie's radius in px: area-true against the largest, never under the floor. */
export function pieRadius(total: number, largest: number): number {
  return Math.max(PIE_MIN_RADIUS_PX, radiusFor(total, largest, PIE_MAX_RADIUS_PX))
}

const floor2 = (value: number) => Math.floor(value * 100) / 100
const ceil2 = (value: number) => Math.ceil(value * 100) / 100

/** The buses' extent, no margin. */
export function pieExtent(pies: GeoPayload["data"]["pies"]): Bbox {
  const lons = pies.map((pie) => pie.lon)
  const lats = pies.map((pie) => pie.lat)
  return [Math.min(...lons), Math.min(...lats), Math.max(...lons), Math.max(...lats)]
}

/** The buses' extent with a margin, not the whole outline. */
export function pieBbox(pies: GeoPayload["data"]["pies"]): Bbox {
  const [west, south, east, north] = pieExtent(pies)
  const padLon = Math.max(MIN_PAD_LON, (east - west) * PAD_SHARE)
  const padLat = Math.max(MIN_PAD_LAT, (north - south) * PAD_SHARE)
  return [
    floor2(west - padLon),
    floor2(south - padLat),
    ceil2(east + padLon),
    ceil2(north + padLat),
  ]
}

/** A position as degrees east and north. */
export function formatLonLat(lon: number, lat: number): string {
  return `${Math.abs(lon).toFixed(2)}°${lon < 0 ? "W" : "E"}, ${Math.abs(lat).toFixed(2)}°${lat < 0 ? "S" : "N"}`
}
