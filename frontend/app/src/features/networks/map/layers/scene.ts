/** The layer stage's scene half, the only place a carrier's CSS colour is parsed. */

import {
  branchWidth,
  colorScale,
  MAX_ARROW_PX,
  MAX_RADIUS_PX,
  MAX_WIDTH_PX,
  maxVisibleTotal,
  radiusFor,
  themeForeground,
  type Bounds,
  type ColorScale,
  type LngLat,
  type Rgb,
  type Scene,
  type SceneLine,
  type ScenePoint,
  type SceneWedge,
} from "@/components/map"
import type { MapGeoResponse } from "@/lib/api/types"
import { parseColor } from "@/lib/registry/colour"
import type { MapEncoding } from "../encoding/use-encoding"
import { glyphSize, type MapGlyphs, type Wedge } from "../glyphs/glyphs"

/** The encoding fields the layer stage reads; a `MapEncoding` satisfies it. */
export type LayerEncoding = Pick<
  MapEncoding,
  "resolutions" | "scale" | "grouped" | "splitActive" | "mono" | "busColormap" | "branchColormap"
>

export interface SceneInput {
  geo: MapGeoResponse
  glyphs: MapGlyphs
  encoding: LayerEncoding
  /** Selected location names. */
  selection: ReadonlySet<string>
  /** The selected line's scene id, `${component}:${name}`. */
  selectedBranch: string | null
  /** Hidden line layer keys, `${component}:${carrier ?? ""}`. */
  hidden: ReadonlySet<string>
  /** The visible map bounds, sizing the ladder to the largest glyph in view. */
  viewBounds: Bounds | null
  colorFor(carrier: string): string
  /** Draw edges along their real geometry instead of the two endpoints. */
  geometry: boolean
  /** The theme whose foreground fills dots and mono glyphs. */
  theme: "light" | "dark"
}

/** The one grey fallback: a colour nothing parses, a value nothing maps. */
const GREY: Rgb = [128, 128, 128]

/** The line layer key the engine filters hidden layers on. */
function layerKeyOf(component: string, carrier: string | null): string {
  return `${component}:${carrier ?? ""}`
}

export interface BranchLayer {
  key: string
  component: string
  carrier: string | null
}

/** Every distinct line layer present in `geo`'s edges, in first-seen order, for the visibility menu. */
export function branchKeys(geo: MapGeoResponse): BranchLayer[] {
  const seen = new Map<string, BranchLayer>()
  const { component, carrier } = geo.edges
  for (let i = 0; i < component.length; i++) {
    const key = layerKeyOf(component[i], carrier[i] ?? null)
    if (!seen.has(key)) seen.set(key, { key, component: component[i], carrier: carrier[i] ?? null })
  }
  return [...seen.values()]
}

/** Opacity of a glyph outside the selection while one exists. */
const DIM_ALPHA = 0.35

/** A bus without a total draws as a dot of this radius, larger when it carries a by-value colour. */
const DOT_PX = 2
const COLOURED_DOT_PX = 5

/** `css` as RGB bytes, grey for anything the parser rejects. */
function rgbOf(css: string): Rgb {
  return parseColor(css) ?? GREY
}

/** A branch's colour: fixed per component, except a carrier-carrying Link takes its carrier's colour. */
function branchColor(
  component: string,
  carrier: string | null,
  colorFor: (c: string) => string,
): Rgb {
  if (component === "Line") return rgbOf("rosybrown")
  if (component === "Transformer") return rgbOf("orange")
  if (component === "Link" && (carrier === null || carrier === "" || carrier === "DC"))
    return rgbOf("darkseagreen")
  return rgbOf(colorFor(carrier ?? ""))
}

/** The largest magnitude in a signed-or-null column, 0 when every entry is null. */
function maxAbs(values: (number | null)[]): number {
  return values.reduce((max: number, v) => (v !== null && Math.abs(v) > max ? Math.abs(v) : max), 0)
}

function within(bounds: Bounds, [lng, lat]: LngLat): boolean {
  return lng >= bounds.west && lng <= bounds.east && lat >= bounds.south && lat <= bounds.north
}

/** The ladder's domain: the largest glyph in view (every glyph when none is) and the largest branch magnitude. */
export function sizeDomain(
  glyphs: MapGlyphs,
  viewBounds: Bounds | null,
): { maxTotal: number; maxBranch: number } {
  const totals = glyphs.buses.map(glyphSize)
  const visible = glyphs.buses.map((g) => viewBounds !== null && within(viewBounds, g.position))
  return {
    maxTotal: maxVisibleTotal(totals, visible),
    maxBranch: glyphs.branchValues ? maxAbs(glyphs.branchValues) : 0,
  }
}

/** The two by-value colour scales, null for a channel without values. */
export function colorScales(
  glyphs: MapGlyphs,
  encoding: LayerEncoding,
): { bus: ColorScale | null; branch: ColorScale | null } {
  return {
    bus: glyphs.busColorValues ? colorScale(glyphs.busColorValues, encoding.busColormap) : null,
    branch: glyphs.branchColorValues
      ? colorScale(glyphs.branchColorValues, encoding.branchColormap)
      : null,
  }
}

/** A value column through its scale, grey for a null value; null without a column. */
function colorColumn(
  values: (number | null)[] | null,
  scale: ColorScale | null,
): (Rgb | null)[] | null {
  if (!values) return null
  return values.map((v) => (v === null || !scale ? null : scale.rgb(v)))
}

export function buildScene(input: SceneInput): Scene {
  const {
    geo,
    glyphs,
    encoding,
    selection,
    selectedBranch,
    hidden,
    viewBounds,
    colorFor,
    geometry,
    theme,
  } = input
  const { scale, splitActive, mono } = encoding
  const foreground = themeForeground(theme)
  const dimOthers = selection.size > 0
  const { maxTotal, maxBranch } = sizeDomain(glyphs, viewBounds)
  const scales = colorScales(glyphs, encoding)
  const busRgb = colorColumn(glyphs.busColorValues, scales.bus)
  const edgeRgb = colorColumn(glyphs.branchColorValues, scales.branch)
  const maxRadiusPx = MAX_RADIUS_PX * scale
  const maxWidthPx = MAX_WIDTH_PX * scale
  const maxArrowPx = MAX_ARROW_PX * scale
  const maxFlow = glyphs.flowValues ? maxAbs(glyphs.flowValues) : 0

  const points: ScenePoint[] = glyphs.buses.map((g) => {
    const selected = selection.has(g.id)
    const alpha = dimOthers && !selected ? DIM_ALPHA : 1
    const fill = busRgb ? (busRgb[g.index] ?? GREY) : foreground
    const toWedge = (w: Wedge): SceneWedge => ({
      value: w.value,
      color: mono ? fill : rgbOf(colorFor(w.carrier)),
    })
    if (glyphSize(g) <= 0) {
      return {
        id: g.id,
        position: g.position,
        radiusPx: busRgb ? COLOURED_DOT_PX : DOT_PX,
        fill,
        wedges: [],
        alpha,
        ring: selected,
      }
    }
    const point: ScenePoint = {
      id: g.id,
      position: g.position,
      radiusPx: radiusFor(g.total, maxTotal, maxRadiusPx),
      fill,
      wedges: g.wedges.map(toWedge),
      alpha,
      ring: selected,
    }
    if (splitActive)
      point.lower = {
        radiusPx: radiusFor(g.negTotal, maxTotal, maxRadiusPx),
        wedges: g.negWedges.map(toWedge),
      }
    return point
  })

  const { edges } = geo
  const lines: SceneLine[] = edges.name.map((name, i) => {
    const component = edges.component[i]
    const carrier = edges.carrier[i] ?? null
    const id = `${component}:${name}`
    const ring = id === selectedBranch
    const touches = selection.has(edges.loc0[i]) || selection.has(edges.loc1[i])
    const value = glyphs.branchValues?.[i] ?? null
    const endpoints: LngLat[] = [
      [edges.x0[i], edges.y0[i]],
      [edges.x1[i], edges.y1[i]],
    ]
    const shape = geometry ? edges.geometry[i] : null
    const line: SceneLine = {
      id,
      layer: layerKeyOf(component, carrier),
      path: shape ? shape.map(([x, y]) => [x, y]) : endpoints,
      widthPx: branchWidth(value === null ? null : Math.abs(value), maxBranch, maxWidthPx),
      color: edgeRgb ? (edgeRgb[i] ?? GREY) : branchColor(component, carrier, colorFor),
      alpha: dimOthers && !touches && !ring ? DIM_ALPHA : 1,
      ring,
    }
    const flow = glyphs.flowValues?.[i] ?? null
    if (flow !== null && flow !== 0) {
      // The head is area-true in |flow| like a radius is in its total.
      line.arrow = {
        headPx: radiusFor(Math.abs(flow), maxFlow, maxArrowPx),
        direction: flow > 0 ? 1 : -1,
      }
    }
    return line
  })

  return { points, lines, rasters: [], shapes: [], hidden }
}
