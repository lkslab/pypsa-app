/**
 * The map lens' deck.gl layers: branch edges, bus pies, zero-total dots and a
 * selection ring. Pure, same inputs give same layers, so MapView can rebuild
 * them in a memo without deck.gl re-diffing for nothing.
 */

import type { Layer } from "@deck.gl/core"
import { LineLayer, ScatterplotLayer, SolidPolygonLayer } from "@deck.gl/layers"
import type { MapGeoResponse } from "@/lib/api/client"
import { branchWidth, degPerPx, radiusFor, wedgeAngles, wedgePolygon, MAX_RADIUS_PX, MAX_WIDTH_PX } from "./glyphs"
import type { BusGlyph } from "./model"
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
  /** The largest bus total in view, from `maxVisibleTotal`. */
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
}

interface EdgeRow {
  i: number
  name: string
  value: number | null
}

interface PieRow {
  i: number
  carrier: string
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

const NAMED_COLOR: Record<string, [number, number, number]> = {
  rosybrown: [188, 143, 143],
  orange: [255, 165, 0],
  darkseagreen: [143, 188, 143],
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

/** A CSS colour string (named, hex or hsl, the shapes `colorFor` and `branchColor` produce) as RGB bytes. */
function cssColor(input: string): [number, number, number] {
  const value = input.trim().toLowerCase()
  const named = NAMED_COLOR[value]
  if (named) return named
  const hex = hexToRgb(value)
  if (hex) return hex
  const hsl = /^hsla?\(\s*(-?[\d.]+)\s*,\s*([\d.]+)%\s*,\s*([\d.]+)%/.exec(value)
  if (hsl) return hslToRgb(Number(hsl[1]), Number(hsl[2]), Number(hsl[3]))
  const rgb = /^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)/.exec(value)
  if (rgb) return [Number(rgb[1]), Number(rgb[2]), Number(rgb[3])]
  return [128, 128, 128]
}

/**
 * The map lens' four layers: branch edges, one wedge row per positive
 * `(bus, carrier)` value, a neutral dot for a bus whose total is 0, and a ring
 * around the selected buses. Row objects carry the payload index `i`, so a
 * pick result can look the rest of the record up in `geo`/`glyphs` without
 * deck.gl having copied it.
 */
export function buildLayers(inputs: LayerInputs): Layer[] {
  const { geo, glyphs, branchValues, maxTotal, scale, zoom, selection, selectedBranch, hidden, dim, colorFor, isDark } =
    inputs
  const dimOthers = dim || selection.size > 0
  const foreground = isDark ? FOREGROUND_DARK : FOREGROUND_LIGHT
  const maxRadiusPx = MAX_RADIUS_PX * scale
  const maxWidthPx = MAX_WIDTH_PX * scale

  const isSelectedBranch = (i: number): boolean =>
    selectedBranch !== null &&
    geo.edges.component[i] === selectedBranch.component &&
    geo.edges.name[i] === selectedBranch.name

  const edgeRows: EdgeRow[] = []
  for (let i = 0; i < geo.edges.name.length; i++) {
    const key: BranchKey = `${geo.edges.component[i]}:${geo.edges.carrier[i] ?? ""}`
    if (hidden.has(key)) continue
    edgeRows.push({ i, name: geo.edges.name[i], value: branchValues[i] })
  }
  const maxBranchValue = branchValues.reduce((max: number, v) => (v !== null && v > max ? v : max), 0)

  const edges = new LineLayer<EdgeRow>({
    id: "edges",
    data: edgeRows,
    getSourcePosition: (d) => [geo.edges.x0[d.i], geo.edges.y0[d.i]],
    getTargetPosition: (d) => [geo.edges.x1[d.i], geo.edges.y1[d.i]],
    getColor: (d) => {
      const loc0 = geo.edges.loc0[d.i]
      const loc1 = geo.edges.loc1[d.i]
      const touches = selection.has(loc0) || selection.has(loc1)
      const dimmed = dimOthers && !touches && !isSelectedBranch(d.i)
      const alpha = dimmed ? ALPHA_DIM : ALPHA_FULL
      const [r, g, b] = cssColor(branchColor(geo.edges.component[d.i], geo.edges.carrier[d.i], colorFor))
      return [r, g, b, alpha]
    },
    getWidth: (d) => {
      const width = branchWidth(d.value, maxBranchValue, maxWidthPx)
      return isSelectedBranch(d.i) ? width + 2 : width
    },
    widthUnits: "pixels",
    pickable: true,
  })

  const pieRows: PieRow[] = []
  const dotRows: DotRow[] = []
  for (const glyph of glyphs) {
    if (glyph.total <= 0) {
      dotRows.push({ i: glyph.index, x: glyph.x, y: glyph.y })
      continue
    }
    const dpp = degPerPx(zoom, glyph.y)
    const radiusPx = radiusFor(glyph.total, maxTotal, maxRadiusPx)
    for (const wedge of wedgeAngles(glyph.wedges)) {
      pieRows.push({
        i: glyph.index,
        carrier: wedge.carrier,
        polygon: wedgePolygon([glyph.x, glyph.y], radiusPx, wedge.start, wedge.end, dpp),
      })
    }
  }

  const pies = new SolidPolygonLayer<PieRow>({
    id: "pies",
    data: pieRows,
    getPolygon: (d) => d.polygon,
    getFillColor: (d) => {
      const selected = selection.has(glyphs[d.i]!.location)
      const alpha = dimOthers && !selected ? ALPHA_DIM : ALPHA_FULL
      const [r, g, b] = cssColor(colorFor(d.carrier))
      return [r, g, b, alpha]
    },
    pickable: true,
  })

  const dots = new ScatterplotLayer<DotRow>({
    id: "dots",
    data: dotRows,
    getPosition: (d) => [d.x, d.y],
    getRadius: 2,
    radiusUnits: "pixels",
    filled: true,
    getFillColor: (d) => {
      const selected = selection.has(glyphs[d.i]!.location)
      const alpha = dimOthers && !selected ? ALPHA_DIM : ALPHA_FULL
      return [foreground[0], foreground[1], foreground[2], alpha]
    },
    pickable: true,
  })

  const selectedRows: SelectedRow[] = glyphs
    .filter((g) => selection.has(g.location))
    .map((g) => ({ i: g.index, x: g.x, y: g.y, radius: radiusFor(g.total, maxTotal, maxRadiusPx) + 2 }))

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

  return [edges, pies, dots, selected]
}
