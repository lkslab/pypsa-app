/**
 * The glyph stage: joins the geo locations and edges to the channel tables
 * into per-bus glyphs and per-edge value columns, plus the per-bus
 * breakdowns hover and the inspector read. Pure, no pixels and no colours;
 * the layer stage sizes and colours what this stage joins.
 */

import type { LngLat } from "@/components/map"
import type { MapGeoResponse } from "@/lib/api/types"
import type { BranchTable, BusTable } from "../data/tables"
import type { MapData } from "../data/use-data"
import type { MapEncoding } from "../encoding/use-encoding"

export interface Wedge {
  carrier: string
  value: number
}

/** One bus glyph, its `id` the location name and the scene id of its point. */
export interface BusGlyph {
  id: string
  index: number
  location: string
  bus: string
  position: LngLat
  total: number
  wedges: Wedge[]
  negTotal: number
  negWedges: Wedge[]
}

/** Everything the glyph stage joins, a value column being null while its channel has no table. */
export interface MapGlyphs {
  buses: BusGlyph[]
  branchValues: (number | null)[] | null
  flowValues: (number | null)[] | null
  busColorValues: (number | null)[] | null
  branchColorValues: (number | null)[] | null
  /** Distinct carriers with a value in the size table, hidden ones included, for the legend's swatches. */
  carriers: string[]
}

/** The glyph stage's output before any payload arrives. */
export const EMPTY_GLYPHS: MapGlyphs = {
  buses: [],
  branchValues: null,
  flowValues: null,
  busColorValues: null,
  branchColorValues: null,
  carriers: [],
}

/** The glyph stage over one geo payload and the channel tables. */
export function buildGlyphs(
  geo: MapGeoResponse,
  data: MapData,
  encoding: Pick<MapEncoding, "splitActive" | "grouped">,
  hiddenCarriers: ReadonlySet<string>,
): MapGlyphs {
  const { busTable, busColorTable, branchTable, branchColorTable, flowTable } = data
  return {
    buses: busGlyphs(geo, busTable, hiddenCarriers, {
      split: encoding.splitActive,
      grouped: encoding.grouped,
    }),
    branchValues: branchTable ? branchValues(geo, branchTable) : null,
    flowValues: flowTable ? branchValues(geo, flowTable) : null,
    busColorValues: busColorTable ? busColorValues(geo, busColorTable) : null,
    branchColorValues: branchColorTable ? branchValues(geo, branchColorTable) : null,
    carriers: glyphCarriers(busTable),
  }
}

/** A glyph's drawn size: the larger of its positive and (split) negative half. */
export function glyphSize(g: BusGlyph): number {
  return Math.max(g.total, g.negTotal)
}

/** `busGlyphs`' shaping options. */
interface BusGlyphOptions {
  /** Draw split circles, positive carriers on top, negative (absolute) below, instead of folding negatives into the positive half. */
  split: boolean
  /** Keep one wedge per carrier. `false` collapses every row of a bus into a single `""`-carrier wedge (and, under split, a single `""`-carrier negWedge). */
  grouped: boolean
}

/**
 * The grouped and collapsed branches of `busGlyphs` share this prologue: skip
 * a table row whose bus has no glyph, whose carrier is hidden, or whose
 * value is null-or-zero. Yields only rows worth drawing, so the two branches
 * diverge only in where a value lands (per-carrier wedges vs. summed totals).
 */
function* validRows(
  table: BusTable,
  glyphsByBus: ReadonlyMap<string, BusGlyph[]>,
  hiddenCarriers: ReadonlySet<string>,
): Generator<{ matches: BusGlyph[]; carrier: string; raw: number }> {
  const { bus, carrier, value } = table
  for (let j = 0; j < bus.length; j++) {
    const matches = glyphsByBus.get(bus[j])
    if (!matches) continue
    if (hiddenCarriers.has(carrier[j])) continue
    const raw = value[j] ?? 0
    if (raw === 0) continue
    yield { matches, carrier: carrier[j], raw }
  }
}

/**
 * One glyph per geo location, in payload order. Joins `table.bus` to
 * `geo.locations.bus`, dropping a table row whose bus has no location. A
 * null cell counts as 0, and hidden carriers are dropped from every half.
 * Positive values always become `wedges`. A negative value is never dropped:
 * when `split` is true it becomes a `negWedge` with its absolute value,
 * contributing to `negTotal`; when `split` is false it instead joins
 * `wedges` with its absolute value. `grouped: false` additionally collapses
 * every row into one wedge (one negWedge under split) per half, carrier `""`.
 */
function busGlyphs(
  geo: MapGeoResponse,
  table: BusTable | undefined,
  hiddenCarriers: ReadonlySet<string>,
  opts: BusGlyphOptions,
): BusGlyph[] {
  const { split, grouped } = opts
  const { locations } = geo
  const glyphs: BusGlyph[] = locations.name.map((location, i) => ({
    id: location,
    index: i,
    location,
    bus: locations.bus[i],
    position: [locations.x[i], locations.y[i]],
    total: 0,
    wedges: [],
    negTotal: 0,
    negWedges: [],
  }))
  if (!table) return glyphs

  const glyphsByBus = new Map<string, BusGlyph[]>()
  for (const glyph of glyphs) {
    const list = glyphsByBus.get(glyph.bus)
    if (list) list.push(glyph)
    else glyphsByBus.set(glyph.bus, [glyph])
  }

  if (grouped) {
    for (const { matches, carrier, raw } of validRows(table, glyphsByBus, hiddenCarriers)) {
      for (const glyph of matches) {
        if (raw > 0) {
          glyph.wedges.push({ carrier, value: raw })
          glyph.total += raw
        } else if (split) {
          glyph.negWedges.push({ carrier, value: -raw })
          glyph.negTotal += -raw
        } else {
          glyph.wedges.push({ carrier, value: -raw })
          glyph.total += -raw
        }
      }
    }
    return glyphs
  }

  const posSums = new Map<BusGlyph, number>()
  const negSums = new Map<BusGlyph, number>()
  for (const { matches, raw } of validRows(table, glyphsByBus, hiddenCarriers)) {
    for (const glyph of matches) {
      if (raw > 0) {
        posSums.set(glyph, (posSums.get(glyph) ?? 0) + raw)
      } else if (split) {
        negSums.set(glyph, (negSums.get(glyph) ?? 0) + -raw)
      } else {
        posSums.set(glyph, (posSums.get(glyph) ?? 0) + -raw)
      }
    }
  }
  for (const glyph of glyphs) {
    const pos = posSums.get(glyph)
    if (pos !== undefined) {
      glyph.wedges.push({ carrier: "", value: pos })
      glyph.total = pos
    }
    const neg = negSums.get(glyph)
    if (neg !== undefined) {
      glyph.negWedges.push({ carrier: "", value: neg })
      glyph.negTotal = neg
    }
  }
  return glyphs
}

/**
 * Branch source values aligned with `geo.edges`, joined on `(component, name)`
 * against `table`. An edge with no matching row is `null`.
 */
function branchValues(geo: MapGeoResponse, table: BranchTable): (number | null)[] {
  const rowByKey = new Map<string, number>()
  const { component, name, value } = table
  for (let j = 0; j < name.length; j++) {
    rowByKey.set(`${component[j]}:${name[j]}`, j)
  }

  return geo.edges.name.map((edgeName, i) => {
    const j = rowByKey.get(`${geo.edges.component[i]}:${edgeName}`)
    return j === undefined ? null : value[j]
  })
}

/**
 * Per-bus color values aligned with `geo.locations`, the net signed sum of
 * every table row whose bus matches, a null cell counting as 0. Unlike
 * `busGlyphs`, this ignores `hiddenCarriers` - color is a per-bus quantity,
 * not a per-carrier breakdown. A location whose bus has no matching row at
 * all is null.
 */
function busColorValues(geo: MapGeoResponse, table: BusTable): (number | null)[] {
  const sums = new Map<string, number>()
  const { bus, value } = table
  for (let j = 0; j < bus.length; j++) {
    sums.set(bus[j], (sums.get(bus[j]) ?? 0) + (value[j] ?? 0))
  }

  return geo.locations.bus.map((busId) => (sums.has(busId) ? sums.get(busId)! : null))
}

/** Distinct carriers with a nonzero value of either sign anywhere in the table, payload order. */
function glyphCarriers(table: BusTable | undefined): string[] {
  if (!table) return []
  const { carrier, value } = table
  const seen = new Set<string>()
  const carriers: string[] = []
  for (let j = 0; j < carrier.length; j++) {
    if ((value[j] ?? 0) === 0) continue
    if (seen.has(carrier[j])) continue
    seen.add(carrier[j])
    carriers.push(carrier[j])
  }
  return carriers
}

/** A bus's per-carrier rows, signed, sorted by |value| descending. Hidden carriers stay in. */
export function breakdown(table: BusTable, bus: string): { carrier: string; value: number }[] {
  const { bus: busCol, carrier, value } = table
  const rows: { carrier: string; value: number }[] = []
  for (let j = 0; j < busCol.length; j++) {
    if (busCol[j] !== bus) continue
    rows.push({ carrier: carrier[j], value: value[j] ?? 0 })
  }
  return rows.sort((a, b) => Math.abs(b.value) - Math.abs(a.value))
}

/** Per-carrier sums across a set of buses, plus how many buses were aggregated. */
export function aggregate(
  table: BusTable,
  buses: readonly string[],
): { rows: { carrier: string; value: number }[]; count: number } {
  const wanted = new Set(buses)
  const { bus: busCol, carrier, value } = table
  const sums = new Map<string, number>()
  for (let j = 0; j < busCol.length; j++) {
    if (!wanted.has(busCol[j])) continue
    sums.set(carrier[j], (sums.get(carrier[j]) ?? 0) + (value[j] ?? 0))
  }
  const rows = [...sums.entries()].map(([carrierId, v]) => ({ carrier: carrierId, value: v }))
  return { rows, count: buses.length }
}
