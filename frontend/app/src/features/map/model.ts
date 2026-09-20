/**
 * The map lens' glyph model: joins geo locations/edges to metric or values
 * tables, and formats values. Pure, no rendering - MapView's callees build
 * glyphs and hover/inspector data from these functions without touching
 * deck.gl.
 */

import type { MapBranchMetrics, MapBusMetrics, MapGeoResponse, MapMetricsResponse } from "@/lib/api/client"
import { formatNumber } from "@/lib/format"
import type { Wedge } from "./glyphs"

/** A small per-bus table: one row per (bus, carrier), joined to a single metric's values. */
export interface BusTable {
  bus: string[]
  carrier: string[]
  value: (number | null)[]
}

/** A small per-branch table: one row per (component, name), joined to a single metric's values. */
export interface BranchTable {
  component: string[]
  name: string[]
  value: (number | null)[]
}

type BusMetricColumns = Omit<MapBusMetrics, "bus" | "carrier">
type BranchMetricColumns = Omit<MapBranchMetrics, "component" | "name" | "carrier">

/** Whether `key` is a genuine, own metric column on `buses` - excludes the id columns (`bus`/`carrier`) and anything not actually present, so a typo or an id column can never be mistaken for a value column. */
function isBusMetricKey(buses: MapBusMetrics, key: string): key is keyof BusMetricColumns {
  return key !== "bus" && key !== "carrier" && Object.hasOwn(buses, key)
}

/** Same as `isBusMetricKey` for the branch id columns (`component`/`name`/`carrier`). */
function isBranchMetricKey(branches: MapBranchMetrics, key: string): key is keyof BranchMetricColumns {
  return key !== "component" && key !== "name" && key !== "carrier" && Object.hasOwn(branches, key)
}

/**
 * A bus table for one statistic column, `metric` being the catalog's
 * statistic name. The backend only sends `null` for a whole results-only
 * column when the network has no results - a case the caller must substitute
 * away before reaching here - so a `null` column at this point is a contract
 * violation, not a normal state to paper over with silent zeros.
 */
export function metricsBusTable(metrics: MapMetricsResponse, metric: string): BusTable {
  const { buses } = metrics
  if (!isBusMetricKey(buses, metric)) throw new Error(`map metrics: bus column "${metric}" is missing`)
  const column = buses[metric]
  if (!column) throw new Error(`map metrics: bus column "${metric}" is missing`)
  return { bus: buses.bus, carrier: buses.carrier, value: column }
}

/** A branch table for one statistic column. See `metricsBusTable` for why a missing column throws instead of falling back. */
export function metricsBranchTable(metrics: MapMetricsResponse, metric: string): BranchTable {
  const { branches } = metrics
  if (!isBranchMetricKey(branches, metric)) throw new Error(`map metrics: branch column "${metric}" is missing`)
  const column = branches[metric]
  if (!column) throw new Error(`map metrics: branch column "${metric}" is missing`)
  return { component: branches.component, name: branches.name, value: column }
}

/** A bus table built directly from a values payload's row, every row stamped with the resolved map carrier. */
export function valuesBusTable(names: string[], row: (number | null)[], carrier: string): BusTable {
  return { bus: names, carrier: names.map(() => carrier), value: row }
}

/** A branch table built directly from a values payload's row, every row stamped with the given component. */
export function valuesBranchTable(component: string, names: string[], row: (number | null)[]): BranchTable {
  return { component: names.map(() => component), name: names, value: row }
}

export interface BusGlyph {
  index: number
  location: string
  bus: string
  x: number
  y: number
  total: number
  wedges: Wedge[]
  negTotal: number
  negWedges: Wedge[]
}

/** A glyph's drawn size: the larger of its positive and (split) negative half. */
export function glyphSize(g: BusGlyph): number {
  return Math.max(g.total, g.negTotal)
}

/** `busGlyphs`' shaping options. */
export interface BusGlyphOptions {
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
export function busGlyphs(
  geo: MapGeoResponse,
  table: BusTable | undefined,
  hiddenCarriers: ReadonlySet<string>,
  opts: BusGlyphOptions,
): BusGlyph[] {
  const { split, grouped } = opts
  const { locations } = geo
  const glyphs: BusGlyph[] = locations.name.map((location, i) => ({
    index: i,
    location,
    bus: locations.bus[i],
    x: locations.x[i],
    y: locations.y[i],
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
 * Branch metric values aligned with `geo.edges`, joined on `(component, name)`
 * against `table`. An edge with no matching row is `null`.
 */
export function branchValues(geo: MapGeoResponse, table: BranchTable | undefined): (number | null)[] {
  if (!table) return geo.edges.name.map(() => null)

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
 * all is null. `table` undefined maps every location to null.
 */
export function busColorValues(geo: MapGeoResponse, table: BusTable | undefined): (number | null)[] {
  if (!table) return geo.locations.name.map(() => null)

  const sums = new Map<string, number>()
  const { bus, value } = table
  for (let j = 0; j < bus.length; j++) {
    sums.set(bus[j], (sums.get(bus[j]) ?? 0) + (value[j] ?? 0))
  }

  return geo.locations.bus.map((busId) => (sums.has(busId) ? sums.get(busId)! : null))
}

/** Distinct carriers with a nonzero value of either sign anywhere in the table, payload order. */
export function glyphCarriers(table: BusTable | undefined): string[] {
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

/** `value` at 3 significant digits, trimmed of float noise and trailing zeros. */
function significant(value: number, digits: number): string {
  if (value === 0) return "0"
  return Number(value.toPrecision(digits)).toString()
}

/**
 * A unit whose base is "M<suffix>" (MW, MWh, ...) scaled to M/G/T<suffix> at
 * 3 significant digits, e.g. 950 -> "950 MW", 12500 -> "12.5 GW". Rounds to 3
 * significant digits BEFORE picking the scale, so a value that rounds up
 * across a boundary (999.6 -> 1000) lands in the next unit instead of
 * displaying as e.g. "1000 MW".
 */
function formatMegaUnit(value: number, unit: string): string {
  const sign = value < 0 ? "-" : ""
  const abs = Number(Math.abs(value).toPrecision(3))
  const suffix = unit.slice(1)
  if (abs < 1000) return `${sign}${significant(abs, 3)} ${unit}`
  if (abs < 1_000_000) return `${sign}${significant(abs / 1000, 3)} G${suffix}`
  return `${sign}${significant(abs / 1_000_000, 3)} T${suffix}`
}

/** Currency in compact k/M/B notation at 3 significant digits, pre-rounded before the scale is picked (see formatMegaUnit). */
function formatCurrency(value: number): string {
  const sign = value < 0 ? "-" : ""
  const abs = Number(Math.abs(value).toPrecision(3))
  if (abs < 1000) return `${sign}${significant(abs, 3)}`
  if (abs < 1_000_000) return `${sign}${significant(abs / 1000, 3)}k`
  if (abs < 1_000_000_000) return `${sign}${significant(abs / 1_000_000, 3)}M`
  return `${sign}${significant(abs / 1_000_000_000, 3)}B`
}

/** `value` rendered for its unit: MW/MWh style M/G/T scaling, compact currency, or a plain number plus the unit. */
export function formatValue(value: number, unit: string): string {
  if (unit === "MW" || unit === "MWh") return formatMegaUnit(value, unit)
  if (unit === "currency") return formatCurrency(value)
  return `${formatNumber(value)} ${unit}`
}
