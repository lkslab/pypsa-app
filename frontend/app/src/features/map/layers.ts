/**
 * The map lens' deck.gl layers, built from a `MapGeoResponse` and the current
 * selection, hidden branch keys and theme. Pure, same inputs give same layers, so
 * MapView can rebuild them in a memo without deck.gl re-diffing for nothing.
 */

import type { Layer } from "@deck.gl/core"
import { LineLayer, ScatterplotLayer } from "@deck.gl/layers"
import type { MapGeoResponse } from "@/lib/api/client"
import type { Selection } from "./selection"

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

export interface LayerOptions {
  selection: Selection
  hidden: ReadonlySet<BranchKey>
  dim: boolean
  colorFor: (c: string) => string
  isDark: boolean
}

interface LocationRow {
  i: number
  name: string
  x: number
  y: number
}

interface EdgeRow {
  i: number
  name: string
  key: BranchKey
  capacity: number | null
}

/** `1 + 3 * capacity / maxCapacity` px, `1` when `capacity` is null or `maxCapacity` is 0. */
function edgeWidth(capacity: number | null, maxCapacity: number): number {
  if (capacity === null || maxCapacity === 0) return 1
  return 1 + (3 * capacity) / maxCapacity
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
 * The map lens' three layers, edges, locations and a ring around the selected
 * locations. Row objects carry the payload index `i`, so a pick result can
 * look the rest of the record up in `geo` without deck.gl having copied it.
 */
export function buildLayers(geo: MapGeoResponse, opts: LayerOptions): Layer[] {
  const { selection, hidden, dim, colorFor, isDark } = opts
  const dimOthers = dim || selection.size > 0
  const ring = isDark ? FOREGROUND_DARK : FOREGROUND_LIGHT

  const locationRows: LocationRow[] = geo.locations.name.map((name, i) => ({
    i,
    name,
    x: geo.locations.x[i],
    y: geo.locations.y[i],
  }))

  const edgeRows: EdgeRow[] = []
  for (let i = 0; i < geo.edges.name.length; i++) {
    const key: BranchKey = `${geo.edges.component[i]}:${geo.edges.carrier[i] ?? ""}`
    if (hidden.has(key)) continue
    edgeRows.push({ i, name: geo.edges.name[i], key, capacity: geo.edges.capacity[i] })
  }
  const maxCapacity = edgeRows.reduce((max, row) => (row.capacity !== null && row.capacity > max ? row.capacity : max), 0)

  const locationFill = cssColor(colorFor(geo.carrier ?? ""))

  const edges = new LineLayer<EdgeRow>({
    id: "edges",
    data: edgeRows,
    getSourcePosition: (d) => [geo.edges.x0[d.i], geo.edges.y0[d.i]],
    getTargetPosition: (d) => [geo.edges.x1[d.i], geo.edges.y1[d.i]],
    getColor: (d) => {
      const loc0 = geo.edges.loc0[d.i]
      const loc1 = geo.edges.loc1[d.i]
      const touches = selection.has(loc0) || selection.has(loc1)
      const alpha = dimOthers && !touches ? ALPHA_DIM : ALPHA_FULL
      const [r, g, b] = cssColor(branchColor(geo.edges.component[d.i], geo.edges.carrier[d.i], colorFor))
      return [r, g, b, alpha]
    },
    getWidth: (d) => edgeWidth(d.capacity, maxCapacity),
    widthUnits: "pixels",
    pickable: true,
  })

  const locations = new ScatterplotLayer<LocationRow>({
    id: "locations",
    data: locationRows,
    getPosition: (d) => [d.x, d.y],
    getRadius: () => 5,
    radiusUnits: "pixels",
    stroked: true,
    filled: true,
    getFillColor: (d) => {
      const selected = selection.has(d.name)
      const alpha = dimOthers && !selected ? ALPHA_DIM : ALPHA_FULL
      return [locationFill[0], locationFill[1], locationFill[2], alpha]
    },
    getLineColor: ring,
    getLineWidth: 1,
    lineWidthUnits: "pixels",
    pickable: true,
  })

  const selected = new ScatterplotLayer<LocationRow>({
    id: "selected",
    data: locationRows.filter((d) => selection.has(d.name)),
    getPosition: (d) => [d.x, d.y],
    getRadius: () => 5,
    radiusUnits: "pixels",
    stroked: true,
    filled: false,
    getLineColor: ring,
    getLineWidth: 2,
    lineWidthUnits: "pixels",
    pickable: false,
  })

  return [edges, locations, selected]
}
