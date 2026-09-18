/**
 * The map lens' glyph model: joins geo locations/edges to metric tables,
 * resolves the fallback when a network has no results, and formats values.
 * Pure, no rendering - MapView's callees build glyphs and hover/inspector
 * data from these functions without touching deck.gl.
 */

import type { MapGeoResponse, MapMetricsResponse } from "@/lib/api/client"
import { formatNumber, humanize } from "@/lib/format"
import type { Wedge } from "./glyphs"

export type BusMetric = "installed_capacity" | "optimal_capacity" | "expanded_capacity" | "capex" | "energy_balance"
export type BranchMetric = "nominal_capacity" | "optimal_capacity" | "expanded_capacity" | "flow"
export type PresetId = "capacity" | "expansion" | "cost" | "balance"

/** The two metrics that vary over time - results-only, resolved through the frames endpoint rather than a static metrics column. */
export function isTimeVarying(metric: BusMetric | BranchMetric): metric is "energy_balance" | "flow" {
  return metric === "energy_balance" || metric === "flow"
}

/** A bus metric backed by a static metrics column, i.e. every metric but the time-varying one. */
export type StaticBusMetric = Exclude<BusMetric, "energy_balance">
/** A branch metric backed by a static metrics column, i.e. every metric but the time-varying one. */
export type StaticBranchMetric = Exclude<BranchMetric, "flow">

export const PRESETS: Record<PresetId, { label: string; buses: BusMetric; branches: BranchMetric }> = {
  capacity: { label: "Capacity", buses: "optimal_capacity", branches: "optimal_capacity" },
  expansion: { label: "Expansion", buses: "expanded_capacity", branches: "expanded_capacity" },
  cost: { label: "Cost", buses: "capex", branches: "optimal_capacity" },
  balance: { label: "Balance", buses: "energy_balance", branches: "flow" },
}

export const BUS_METRICS: { id: BusMetric; label: string; needsResults: boolean; timeVarying: boolean }[] = [
  { id: "installed_capacity", label: humanize("installed_capacity"), needsResults: false, timeVarying: false },
  { id: "optimal_capacity", label: humanize("optimal_capacity"), needsResults: true, timeVarying: false },
  { id: "expanded_capacity", label: humanize("expanded_capacity"), needsResults: true, timeVarying: false },
  { id: "capex", label: humanize("capex"), needsResults: true, timeVarying: false },
  { id: "energy_balance", label: humanize("energy_balance"), needsResults: true, timeVarying: true },
]

export const BRANCH_METRICS: { id: BranchMetric; label: string; needsResults: boolean; timeVarying: boolean }[] = [
  { id: "nominal_capacity", label: humanize("nominal_capacity"), needsResults: false, timeVarying: false },
  { id: "optimal_capacity", label: humanize("optimal_capacity"), needsResults: true, timeVarying: false },
  { id: "expanded_capacity", label: humanize("expanded_capacity"), needsResults: true, timeVarying: false },
  { id: "flow", label: humanize("flow"), needsResults: true, timeVarying: true },
]

/** The preset whose bus and branch metric both match, or null for a custom combination. */
export function presetOf(buses: BusMetric, branches: BranchMetric): PresetId | null {
  for (const id of Object.keys(PRESETS) as PresetId[]) {
    const preset = PRESETS[id]
    if (preset.buses === buses && preset.branches === branches) return id
  }
  return null
}

/**
 * The metric each glyph actually draws, with the has-results fallback applied.
 * `metrics` undefined, like `has_results: false`, is the unsolved case: a
 * results-only metric falls back to the one results-free metric of its kind.
 */
export function resolveMetrics(
  metrics: MapMetricsResponse | undefined,
  buses: BusMetric,
  branches: BranchMetric,
): { bus: { metric: BusMetric; fallback: boolean }; branch: { metric: BranchMetric; fallback: boolean } } {
  const hasResults = metrics?.has_results ?? false
  const bus =
    !hasResults && buses !== "installed_capacity"
      ? { metric: "installed_capacity" as const, fallback: true }
      : { metric: buses, fallback: false }
  const branch =
    !hasResults && branches !== "nominal_capacity"
      ? { metric: "nominal_capacity" as const, fallback: true }
      : { metric: branches, fallback: false }
  return { bus, branch }
}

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

/**
 * A bus table for one static metric. The backend only sends `null` for a
 * whole results-only column when `has_results` is false, a case
 * `resolveMetrics` already substitutes away before any caller reaches here -
 * so a `null` column at this point is a contract violation, not a normal
 * state to paper over with silent zeros.
 */
export function metricsBusTable(metrics: MapMetricsResponse, metric: StaticBusMetric): BusTable {
  const column = metrics.buses[metric]
  if (!column) throw new Error(`map metrics: bus column "${metric}" is missing`)
  return { bus: metrics.buses.bus, carrier: metrics.buses.carrier, value: column }
}

/** A branch table for one static metric. See `metricsBusTable` for why a missing column throws instead of falling back. */
export function metricsBranchTable(metrics: MapMetricsResponse, metric: StaticBranchMetric): BranchTable {
  const column = metrics.branches[metric]
  if (!column) throw new Error(`map metrics: branch column "${metric}" is missing`)
  return { component: metrics.branches.component, name: metrics.branches.name, value: column }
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

/**
 * One glyph per geo location, in payload order. Joins `table.bus` to
 * `geo.locations.bus`, dropping a table row whose bus has no location. A
 * null cell counts as 0, and hidden carriers are dropped from every half.
 * Positive values always become `wedges`. Negative values are excluded
 * entirely when `split` is false (phase 2's rule); when `split` is true they
 * become `negWedges` with their absolute value, contributing to `negTotal`.
 */
export function busGlyphs(
  geo: MapGeoResponse,
  table: BusTable | undefined,
  hiddenCarriers: ReadonlySet<string>,
  split: boolean,
): BusGlyph[] {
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

  const { bus, carrier, value } = table
  for (let j = 0; j < bus.length; j++) {
    const matches = glyphsByBus.get(bus[j])
    if (!matches) continue
    if (hiddenCarriers.has(carrier[j])) continue
    const raw = value[j] ?? 0
    if (raw === 0) continue
    for (const glyph of matches) {
      if (raw > 0) {
        glyph.wedges.push({ carrier: carrier[j], value: raw })
        glyph.total += raw
      } else if (split) {
        glyph.negWedges.push({ carrier: carrier[j], value: -raw })
        glyph.negTotal += -raw
      }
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
