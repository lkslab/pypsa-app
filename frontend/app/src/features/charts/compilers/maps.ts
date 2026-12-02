/** What the grid and geometry compilers share: the frame under the data, the geo component and the value scale. */
import type {
  ContinuousVisualMapComponentOption,
  GeoComponentOption,
  PiecewiseVisualMapComponentOption,
} from "echarts"
import type { ChartTheme } from "@/lib/registry/chart-tokens"
import type { GeoJson } from "../basemaps"
import { formatQuantity } from "../format"
import { geoScale, type Bbox, type BandPiece, type ScaleLegend } from "../geo-style"
import { quantityLabel } from "./labels"
import { FONT, landStyle, textStyle } from "./theme"
import type { Compiled } from "./types"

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

/**
 * The map under the data: the context features, else Europe when the data lies in it, else nothing. Never tiles.
 * `extent` is the unpadded data box the Europe test runs on, the bbox when absent.
 */
export function frameMap(frame: {
  bbox: Bbox
  extent?: Bbox
  context?: unknown[] | null
  key?: string
}): {
  map: string
  maps: Compiled["maps"]
  basemap?: string
} {
  if (frame.context && frame.context.length > 0) {
    const key = `ctx-${frame.key ?? hash(JSON.stringify(frame.context))}`
    return { map: key, maps: [{ key, geojson: featureCollection(frame.context) }] }
  }
  if (inEurope(frame.extent ?? frame.bbox))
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

export function geoComponent(
  bbox: Bbox,
  map: string,
  theme: ChartTheme,
  bottom: number,
  /** Px of room on every side, for symbols and strokes that reach past their coordinates. */
  pad = 0,
): GeoComponentOption {
  return {
    map,
    roam: false,
    boundingCoords: boundingCoords(bbox),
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

export interface Scale {
  visualMap: ContinuousVisualMapComponentOption | PiecewiseVisualMapComponentOption
  /** The px the plot gives up under it. */
  reserve: number
  /** The colour the scale gives `value`, as the ECharts visual map would; null where it draws nothing (outside a set range). */
  colorOf(value: number): string | null
  legend: ScaleLegend
}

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
  const { theme } = spec
  const scale = geoScale(spec)
  const { unit, low, high, colors, legend, colorOf } = scale
  if (scale.pieces) {
    return { ...pieceScale(scale.pieces as BandPiece[], theme, spec.dimension), colorOf, legend }
  }
  const ends = [low, high].map((bound) => formatQuantity(bound, unit))
  return {
    visualMap: {
      type: "continuous",
      ...(spec.dimension !== undefined && { dimension: spec.dimension }),
      left: INSET,
      bottom: INSET,
      padding: 0,
      textStyle: textStyle(theme, FONT.text, theme.muted),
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
    colorOf,
    legend,
  }
}
