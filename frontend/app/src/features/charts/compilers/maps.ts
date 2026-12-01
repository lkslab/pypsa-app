/** What the grid and geometry compilers share: the frame under the data, the geo component and the value scale. */
import type {
  ContinuousVisualMapComponentOption,
  GeoComponentOption,
  PiecewiseVisualMapComponentOption,
} from "echarts"
import { colorRamp } from "@/components/map"
import type { ChartTheme } from "@/lib/registry/chart-tokens"
import { mix } from "@/lib/registry/colour"
import type { GeoJson } from "../basemaps"
import { formatQuantity } from "./format"
import { quantityLabel } from "./labels"
import { FONT, landStyle, textStyle } from "./theme"
import type { Compiled, GeometryData, GridData } from "./types"

export const INSET = 8
/** Room under the plot for the value scale. */
export const SCALE_PX = 40
const BAR_PX = 140
const BAR_GAP_PX = 10
const PIECE_PX = 10
const PIECE_GAP_PX = 6
/** The extent of the `europe_countries` basemap as west, south, east, north. */
const EUROPE: readonly number[] = [-25, 33, 45, 72]
const EMPTY = "empty"

type Bbox = GridData["bbox"]

const inEurope = ([west, south, east, north]: Bbox): boolean =>
  west >= EUROPE[0]! && south >= EUROPE[1]! && east <= EUROPE[2]! && north <= EUROPE[3]!

/** A short stable hash, so equal context features share one registered map. */
function hash(text: string): string {
  let h = 5381
  for (let i = 0; i < text.length; i++) h = ((h << 5) + h + text.charCodeAt(i)) | 0
  return (h >>> 0).toString(36)
}

export function featureCollection(features: unknown[]): GeoJson {
  return { type: "FeatureCollection", features } as unknown as GeoJson
}

/** The map under the data: the context features, else Europe when the bbox lies in it, else nothing. Never tiles. */
export function frameMap(data: GridData | GeometryData): {
  map: string
  maps: Compiled["maps"]
  basemap?: string
} {
  if (data.context && data.context.length > 0) {
    const key = `ctx-${"key" in data ? data.key : hash(JSON.stringify(data.context))}`
    return { map: key, maps: [{ key, geojson: featureCollection(data.context) }] }
  }
  if (inEurope(data.bbox))
    return { map: "europe_countries", maps: undefined, basemap: "europe_countries" }
  return { map: EMPTY, maps: [{ key: EMPTY, geojson: featureCollection([]) }] }
}

/** `boundingCoords` of a bbox: top-left and bottom-right as lon, lat. */
export const boundingCoords = ([west, south, east, north]: Bbox): number[][] => [
  [west, north],
  [east, south],
]

/** The box every layer of the chart shares, so the frame and the data series line up. */
export function layoutBox(bottom: number, pad = 0) {
  const edge = INSET + pad
  return { left: edge, right: edge, top: edge, bottom: edge + bottom }
}

/** The unit as shown: nothing for CF's dimensionless `1` or an empty one. */
export function visibleUnit(unit: string | null | undefined): string | undefined {
  const trimmed = unit?.trim()
  return trimmed && trimmed !== "1" ? trimmed : undefined
}

export function geoComponent(
  data: GridData | GeometryData,
  map: string,
  theme: ChartTheme,
  bottom: number,
  /** Px of room on every side, for symbols and strokes that reach past their coordinates. */
  pad = 0,
): GeoComponentOption {
  return {
    map,
    roam: false,
    boundingCoords: boundingCoords(data.bbox),
    ...layoutBox(bottom, pad),
    emphasis: { disabled: true },
    select: { disabled: true },
    silent: true,
    itemStyle: landStyle(theme),
  }
}

export interface ScaleSpec {
  values: number[]
  unit: string | null | undefined
  bands?: number | number[] | null
  range?: [number, number] | null
  theme: ChartTheme
  /** The value dimension of the series the scale colours. */
  dimension?: number
}

type BandPiece = {
  lt?: number
  gt?: number
  min?: number
  max?: number
  color: string
  label: string
}

export interface Scale {
  visualMap: ContinuousVisualMapComponentOption | PiecewiseVisualMapComponentOption
  /** The px the plot gives up under it. */
  reserve: number
  /** The colour the scale gives `value`, as the ECharts visual map would; null where it draws nothing (outside a set range). */
  colorOf(value: number): string | null
  legend: ScaleLegend
}

export type ScaleLegend =
  | { kind: "ramp"; gradient: string; low: number; high: number }
  | { kind: "bands"; pieces: { color: string; label: string }[] }

/** A vertical piecewise legend in the bottom-left corner, and the room under the plot it takes. */
export function pieceScale(
  pieces: PiecewiseVisualMapComponentOption["pieces"] & {},
  theme: ChartTheme,
  dimension?: number,
): { visualMap: PiecewiseVisualMapComponentOption; reserve: number } {
  return {
    visualMap: {
      type: "piecewise",
      ...(dimension !== undefined && { dimension }),
      left: INSET,
      bottom: INSET,
      padding: 0,
      textStyle: textStyle(theme, FONT.text, theme.muted),
      orient: "vertical",
      pieces,
      itemWidth: 14,
      itemHeight: PIECE_PX,
      itemGap: PIECE_GAP_PX,
      itemSymbol: "rect",
    },
    reserve: pieces.length * (PIECE_PX + PIECE_GAP_PX) + INSET,
  }
}

export function valueScale(spec: ScaleSpec): Scale {
  const { values, bands, range, theme } = spec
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
  const common = {
    ...(spec.dimension !== undefined && { dimension: spec.dimension }),
    left: INSET,
    bottom: INSET,
    padding: 0,
    textStyle: textStyle(theme, FONT.text, theme.muted),
  }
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
    // Open-ended end pieces keep values beyond the edges on the end colours, not ECharts' outOfRange grey.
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
      ...pieceScale(pieces, theme, spec.dimension),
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
  const ends = [low, high].map((bound) => formatQuantity(bound, unit))
  const colors = colorRamp(name, 16)
  return {
    visualMap: {
      type: "continuous",
      ...common,
      orient: "horizontal",
      min: low,
      max: high,
      calculable: false,
      itemHeight: BAR_PX,
      text: [ends[1]!, ends[0]!],
      textGap: BAR_GAP_PX,
      inRange: { color: colors },
      controller: { inRange: { color: colors } },
      formatter: quantityLabel(unit),
    },
    reserve: SCALE_PX,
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
