/**
 * The map lens' deck.gl layers: branch edges, bus pies, flow arrows,
 * zero-total dots and a selection ring. Pure, same inputs give same layers,
 * and built in two halves - `buildBaseLayers` (zoom-independent) and
 * `buildGlyphLayers` (zoom-dependent) - so a zoom change rebuilds only the
 * pie and flow geometry while the other layers keep their data identity.
 */

import type { Layer } from "@deck.gl/core"
import { LineLayer, PathLayer, ScatterplotLayer, SolidPolygonLayer } from "@deck.gl/layers"
import type { MapGeoResponse } from "@/lib/api/client"
import { NULL_RGB } from "./color-scale"
import { CSS_NAMED_COLORS } from "./css-colors"
import {
  arrowHead,
  arrowPolygon,
  branchWidth,
  degPerPx,
  halfWedgeAngles,
  radiusFor,
  wedgeAngles,
  wedgePolygon,
  MAX_ARROW_PX,
  MAX_RADIUS_PX,
  MAX_WIDTH_PX,
} from "./glyphs"
import { glyphSize, type BusGlyph } from "./model"
import type { Selection, SelectedBranch } from "./selection"

export type BranchKey = string

const ALPHA_FULL = 255
const ALPHA_DIM = Math.round(0.35 * 255)

const FOREGROUND_LIGHT: [number, number, number, number] = [10, 10, 10, ALPHA_FULL]
const FOREGROUND_DARK: [number, number, number, number] = [245, 245, 245, ALPHA_FULL]

/** Every distinct `${component}:${carrier ?? ""}` present in `geo`'s edges, with a count. */
export function branchKeys(
  geo: MapGeoResponse,
): { key: BranchKey; component: string; carrier: string | null; count: number }[] {
  const byKey = new Map<BranchKey, { component: string; carrier: string | null; count: number }>()
  const { component, carrier } = geo.edges
  for (let i = 0; i < component.length; i++) {
    const key = `${component[i]}:${carrier[i] ?? ""}`
    const existing = byKey.get(key)
    if (existing) existing.count += 1
    else byKey.set(key, { component: component[i], carrier: carrier[i], count: 1 })
  }
  return [...byKey.entries()].map(([key, v]) => ({ key, ...v }))
}

/** A branch's line colour, fixed per component, except a carrier-carrying Link uses its carrier's colour. */
export function branchColor(
  component: string,
  carrier: string | null,
  colorFor: (c: string) => string,
): string {
  if (component === "Line") return "rosybrown"
  if (component === "Transformer") return "orange"
  if (component === "Link" && (carrier === null || carrier === "" || carrier === "DC")) return "darkseagreen"
  return colorFor(carrier ?? "")
}

export interface LayerInputs {
  geo: MapGeoResponse
  glyphs: BusGlyph[]
  branchValues: (number | null)[]
  /** The largest bus glyph size in view, from `maxVisibleTotal` - under split, a bus's glyph size is the max of its two halves, not its net total. */
  maxTotal: number
  /** The `scale` tab field, as a number. */
  scale: number
  zoom: number
  selection: Selection
  selectedBranch: SelectedBranch | null
  hidden: ReadonlySet<BranchKey>
  dim: boolean
  colorFor: (c: string) => string
  isDark: boolean
  /** Draw bus glyphs as split circles: positive carriers on top, negative (as absolute values) below. */
  split: boolean
  /** Signed flow values aligned with `geo.edges`, drawing a flow-arrow layer scaled to their own max magnitude - null when the flow channel is off. `branchValues` still drives edge width independently. */
  flowValues: (number | null)[] | null
  /** Fill every bus glyph wedge with the theme foreground colour instead of its carrier's colour. */
  mono: boolean
  /** Per-bus by-value fill, aligned with glyph index. A null entry falls back to `NULL_RGB`, a null array leaves mono wedges and dots on the theme foreground. */
  busColorRgb: ([number, number, number] | null)[] | null
  /** Per-edge by-value colour, aligned with `geo.edges`. A null entry falls back to `NULL_RGB`, a null array leaves edges and flow arrows on `branchColor`. */
  edgeColorRgb: ([number, number, number] | null)[] | null
  /** Draw edges along `geo.edges.geometry` as a PathLayer instead of a straight LineLayer. A null geometry entry still falls back to the edge's two endpoints. */
  pathGeometry: boolean
}

interface EdgeRow {
  i: number
  value: number | null
}

interface PieRow {
  i: number
  carrier: string
  polygon: [number, number][]
}

interface FlowRow {
  i: number
  polygon: [number, number][]
}

interface DotRow {
  i: number
  x: number
  y: number
}

interface SelectedRow {
  i: number
  x: number
  y: number
  radius: number
}

function hexToRgb(value: string): [number, number, number] | null {
  const m = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(value)
  if (!m) return null
  const digits = m[1].length === 3 ? m[1].split("").map((c) => c + c).join("") : m[1]
  const num = Number.parseInt(digits, 16)
  return [(num >> 16) & 255, (num >> 8) & 255, num & 255]
}

function hslToRgb(h: number, s: number, l: number): [number, number, number] {
  const sat = s / 100
  const lig = l / 100
  const k = (n: number) => (n + h / 30) % 12
  const a = sat * Math.min(lig, 1 - lig)
  const f = (n: number) => lig - a * Math.max(-1, Math.min(k(n) - 3, 9 - k(n), 1))
  return [Math.round(f(0) * 255), Math.round(f(8) * 255), Math.round(f(4) * 255)]
}

/** The largest absolute value in a signed-or-null column, 0 when every entry is null. */
export function maxAbs(values: (number | null)[]): number {
  return values.reduce((max: number, v) => (v !== null && Math.abs(v) > max ? Math.abs(v) : max), 0)
}

/** A CSS colour string (named, hex or hsl, the shapes `colorFor` and `branchColor` produce) as RGB bytes. */
function cssColor(input: string): [number, number, number] {
  const value = input.trim().toLowerCase()
  const named = CSS_NAMED_COLORS[value]
  if (named) return named
  const hex = hexToRgb(value)
  if (hex) return hex
  const hsl = /^hsla?\(\s*(-?[\d.]+)\s*,\s*([\d.]+)%\s*,\s*([\d.]+)%/.exec(value)
  if (hsl) return hslToRgb(Number(hsl[1]), Number(hsl[2]), Number(hsl[3]))
  const rgb = /^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)/.exec(value)
  if (rgb) return [Number(rgb[1]), Number(rgb[2]), Number(rgb[3])]
  return [128, 128, 128]
}

/** The zoom-independent half of `LayerInputs`: everything the edge, dot and selection layers draw from. */
export type BaseLayerInputs = Omit<LayerInputs, "zoom" | "flowValues" | "split" | "mono">

/** The zoom-dependent half of `LayerInputs`: everything the pie-wedge and flow-arrow layers draw from. */
export type GlyphLayerInputs = Omit<LayerInputs, "pathGeometry" | "branchValues">

export interface BaseLayers {
  edges: Layer
  dots: Layer
  selected: Layer
}

export interface GlyphLayers {
  flows: Layer | null
  pies: Layer
}

/** Dim state, theme foreground, the edge colour closures and the hidden-filtered edge indices shared by both layer builders. */
function layerContext(
  inputs: Pick<
    LayerInputs,
    "geo" | "selection" | "selectedBranch" | "hidden" | "dim" | "colorFor" | "isDark" | "edgeColorRgb"
  >,
) {
  const { geo, selection, selectedBranch, hidden, dim, colorFor, isDark, edgeColorRgb } = inputs
  const dimOthers = dim || selection.size > 0
  const foreground = isDark ? FOREGROUND_DARK : FOREGROUND_LIGHT

  const isSelectedBranch = (i: number): boolean =>
    selectedBranch !== null &&
    geo.edges.component[i] === selectedBranch.component &&
    geo.edges.name[i] === selectedBranch.name

  const edgeAlpha = (i: number): number => {
    const loc0 = geo.edges.loc0[i]
    const loc1 = geo.edges.loc1[i]
    const touches = selection.has(loc0) || selection.has(loc1)
    const dimmed = dimOthers && !touches && !isSelectedBranch(i)
    return dimmed ? ALPHA_DIM : ALPHA_FULL
  }
  const edgeRgb = (i: number): [number, number, number] =>
    edgeColorRgb
      ? edgeColorRgb[i] ?? NULL_RGB
      : cssColor(branchColor(geo.edges.component[i], geo.edges.carrier[i], colorFor))

  const visibleEdges: number[] = []
  for (let i = 0; i < geo.edges.name.length; i++) {
    const key: BranchKey = `${geo.edges.component[i]}:${geo.edges.carrier[i] ?? ""}`
    if (hidden.has(key)) continue
    visibleEdges.push(i)
  }

  return { dimOthers, foreground, isSelectedBranch, edgeAlpha, edgeRgb, visibleEdges }
}

/**
 * The zoom-independent layers: branch edges, a neutral dot for a bus whose
 * total is 0, and a ring around the selected buses. Row objects carry the
 * payload index `i`, so a pick result can look the rest of the record up in
 * `geo`/`glyphs` without deck.gl having copied it. Split from
 * `buildGlyphLayers` so a zoom change never hands deck.gl fresh data for
 * layers whose geometry does not depend on it.
 */
export function buildBaseLayers(inputs: BaseLayerInputs): BaseLayers {
  const { geo, glyphs, branchValues, maxTotal, scale, selection, busColorRgb, pathGeometry } = inputs
  const { dimOthers, foreground, isSelectedBranch, edgeAlpha, edgeRgb, visibleEdges } = layerContext(inputs)
  const maxRadiusPx = MAX_RADIUS_PX * scale
  const maxWidthPx = MAX_WIDTH_PX * scale

  const edgeRows: EdgeRow[] = visibleEdges.map((i) => ({ i, value: branchValues[i] }))
  // Edge width is a magnitude source - a signed value's width uses |value|
  // unconditionally, scaled against the largest magnitude, not the max value.
  const maxBranchValue = maxAbs(branchValues)

  const edgeColor = (d: EdgeRow): [number, number, number, number] => [...edgeRgb(d.i), edgeAlpha(d.i)]
  const edgeWidth = (d: EdgeRow): number => {
    const value = d.value === null ? null : Math.abs(d.value)
    const width = branchWidth(value, maxBranchValue, maxWidthPx)
    return isSelectedBranch(d.i) ? width + 2 : width
  }
  // geo.edges.geometry's contract is a list of [x, y] vertex pairs per edge
  // (or null), looser than deck.gl's own fixed-length Position tuple.
  const edgePath = (i: number): [number, number][] =>
    (geo.edges.geometry[i] as [number, number][] | null) ?? [
      [geo.edges.x0[i], geo.edges.y0[i]],
      [geo.edges.x1[i], geo.edges.y1[i]],
    ]

  const edges = pathGeometry
    ? new PathLayer<EdgeRow>({
        id: "edges",
        data: edgeRows,
        getPath: (d) => edgePath(d.i),
        getColor: edgeColor,
        getWidth: edgeWidth,
        widthUnits: "pixels",
        pickable: true,
      })
    : new LineLayer<EdgeRow>({
        id: "edges",
        data: edgeRows,
        getSourcePosition: (d) => [geo.edges.x0[d.i], geo.edges.y0[d.i]],
        getTargetPosition: (d) => [geo.edges.x1[d.i], geo.edges.y1[d.i]],
        getColor: edgeColor,
        getWidth: edgeWidth,
        widthUnits: "pixels",
        pickable: true,
      })

  const dotRows: DotRow[] = []
  for (const glyph of glyphs) {
    if (glyphSize(glyph) <= 0) dotRows.push({ i: glyph.index, x: glyph.x, y: glyph.y })
  }

  const dots = new ScatterplotLayer<DotRow>({
    id: "dots",
    data: dotRows,
    getPosition: (d) => [d.x, d.y],
    getRadius: busColorRgb ? 5 : 2,
    radiusUnits: "pixels",
    filled: true,
    getFillColor: (d) => {
      const selected = selection.has(glyphs[d.i]!.location)
      const alpha = dimOthers && !selected ? ALPHA_DIM : ALPHA_FULL
      const [r, g, b] = busColorRgb ? busColorRgb[d.i] ?? NULL_RGB : foreground
      return [r, g, b, alpha]
    },
    pickable: true,
  })

  const selectedRows: SelectedRow[] = glyphs
    .filter((g) => selection.has(g.location))
    .map((g) => ({ i: g.index, x: g.x, y: g.y, radius: radiusFor(glyphSize(g), maxTotal, maxRadiusPx) + 2 }))

  const selected = new ScatterplotLayer<SelectedRow>({
    id: "selected",
    data: selectedRows,
    getPosition: (d) => [d.x, d.y],
    getRadius: (d) => d.radius,
    radiusUnits: "pixels",
    stroked: true,
    filled: false,
    getLineColor: foreground,
    getLineWidth: 2,
    lineWidthUnits: "pixels",
    pickable: false,
  })

  return { edges, dots, selected }
}

/**
 * The zoom-dependent layers: one wedge row per positive `(bus, carrier)`
 * value and a flow arrow per nonzero flow edge, both built in degrees from
 * pixel radii via the degrees-per-pixel conversion at the published zoom.
 */
export function buildGlyphLayers(inputs: GlyphLayerInputs): GlyphLayers {
  const { geo, glyphs, maxTotal, scale, zoom, selection, colorFor, split, flowValues, mono, busColorRgb } = inputs
  const { dimOthers, foreground, edgeAlpha, edgeRgb, visibleEdges } = layerContext(inputs)
  const maxRadiusPx = MAX_RADIUS_PX * scale
  const maxArrowPx = MAX_ARROW_PX * scale

  const flowRows: FlowRow[] = []
  if (flowValues) {
    const maxFlowValue = maxAbs(flowValues)
    for (const i of visibleEdges) {
      const value = flowValues[i]
      if (value === null || value === 0) continue
      const midY = (geo.edges.y0[i] + geo.edges.y1[i]) / 2
      const dpp = degPerPx(zoom, midY)
      const headPx = arrowHead(value, maxFlowValue, maxArrowPx)
      const p0: [number, number] = [geo.edges.x0[i], geo.edges.y0[i]]
      const p1: [number, number] = [geo.edges.x1[i], geo.edges.y1[i]]
      const [from, to] = value > 0 ? [p0, p1] : [p1, p0]
      const polygon = arrowPolygon(from, to, headPx, dpp)
      if (polygon.length === 0) continue
      flowRows.push({ i, polygon })
    }
  }

  const flowsLayer = flowValues
    ? new SolidPolygonLayer<FlowRow>({
        id: "flows",
        data: flowRows,
        getPolygon: (d) => d.polygon,
        getFillColor: (d) => [...edgeRgb(d.i), edgeAlpha(d.i)],
        pickable: true,
      })
    : null

  const pieRows: PieRow[] = []
  for (const glyph of glyphs) {
    // A zero-total glyph is `buildBaseLayers`' neutral dot, not a pie.
    if (glyphSize(glyph) <= 0) continue
    const dpp = degPerPx(zoom, glyph.y)
    if (split) {
      const upperRadiusPx = radiusFor(glyph.total, maxTotal, maxRadiusPx)
      for (const wedge of halfWedgeAngles(glyph.wedges, "upper")) {
        pieRows.push({
          i: glyph.index,
          carrier: wedge.carrier,
          polygon: wedgePolygon([glyph.x, glyph.y], upperRadiusPx, wedge.start, wedge.end, dpp),
        })
      }
      const lowerRadiusPx = radiusFor(glyph.negTotal, maxTotal, maxRadiusPx)
      for (const wedge of halfWedgeAngles(glyph.negWedges, "lower")) {
        pieRows.push({
          i: glyph.index,
          carrier: wedge.carrier,
          polygon: wedgePolygon([glyph.x, glyph.y], lowerRadiusPx, wedge.start, wedge.end, dpp),
        })
      }
    } else {
      const radiusPx = radiusFor(glyph.total, maxTotal, maxRadiusPx)
      for (const wedge of wedgeAngles(glyph.wedges)) {
        pieRows.push({
          i: glyph.index,
          carrier: wedge.carrier,
          polygon: wedgePolygon([glyph.x, glyph.y], radiusPx, wedge.start, wedge.end, dpp),
        })
      }
    }
  }

  const pies = new SolidPolygonLayer<PieRow>({
    id: "pies",
    data: pieRows,
    getPolygon: (d) => d.polygon,
    getFillColor: (d) => {
      const selected = selection.has(glyphs[d.i]!.location)
      const alpha = dimOthers && !selected ? ALPHA_DIM : ALPHA_FULL
      const [r, g, b] = mono ? (busColorRgb ? busColorRgb[d.i] ?? NULL_RGB : foreground) : cssColor(colorFor(d.carrier))
      return [r, g, b, alpha]
    },
    pickable: true,
  })

  return { flows: flowsLayer, pies }
}

/** The full layer list in draw order: edges, flows when present, pies, dots, selected. */
export function composeLayers(base: BaseLayers, glyph: GlyphLayers): Layer[] {
  const { edges, dots, selected } = base
  const { flows, pies } = glyph
  return flows ? [edges, flows, pies, dots, selected] : [edges, pies, dots, selected]
}

/** Both halves built from one input set, composed in draw order. */
export function buildLayers(inputs: LayerInputs): Layer[] {
  return composeLayers(buildBaseLayers(inputs), buildGlyphLayers(inputs))
}
