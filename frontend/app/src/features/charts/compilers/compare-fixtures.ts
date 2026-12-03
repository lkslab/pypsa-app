/** Tidy compare payloads for the compare compiler tests. */
import { tableFixture } from "./test-fixtures"
import type { Encoding, TablePayload } from "./types"

export const BASE = "m-base"
export const MEMBERS = [
  { id: BASE, name: "Base" },
  { id: "m-50", name: "CO2 50" },
  { id: "m-150", name: "CO2 150" },
]

type Rows = TablePayload["data"]["rows"]

interface Spec {
  columns: string[]
  rows: Rows
  encoding: Pick<Encoding, "x" | "series"> & { facet?: string | null }
  unit?: string | null
  reference?: string | null
  ordinal?: boolean
  notes?: string[]
  members?: { id: string; name: string }[]
}

/** A compare payload with the table swapped into the gallery fixture. */
export function comparePayload(spec: Spec): TablePayload {
  const base = tableFixture("compare.stacked")
  return {
    ...base,
    unit: spec.unit ?? null,
    notes: spec.notes ?? [],
    networks: spec.members ?? MEMBERS,
    reference: spec.reference ?? null,
    ordinal: spec.ordinal ?? false,
    data: {
      ...base.data,
      columns: spec.columns,
      rows: spec.rows,
      encoding: { time: false, facet: null, layout: "overlay", ...spec.encoding },
    },
  }
}

/** The stacked form, every member including the reference. */
export function stackedPayload(rows?: Rows, unit = "EUR"): TablePayload {
  return comparePayload({
    columns: ["network", "sector", "value"],
    rows: rows ?? [
      [BASE, "Power", 60],
      [BASE, "Heat", 40],
      ["m-50", "Power", 70],
      ["m-50", "Heat", -10],
      ["m-150", "Power", 90],
      ["m-150", "Heat", 30],
    ],
    encoding: { x: "network", series: "sector" },
    unit,
    reference: BASE,
  })
}

/** The delta form against `BASE`, without the reference's rows. */
export function deltaPayload(rows: Rows, unit = "EUR", members = MEMBERS): TablePayload {
  return comparePayload({
    columns: ["network", "sector", "value", "change"],
    rows,
    encoding: { x: "network", series: "sector" },
    unit,
    reference: BASE,
    members,
  })
}

/** The dots form, change rows without the reference. */
export function dotsPayload(rows: Rows, change: boolean, unit = "EUR"): TablePayload {
  return comparePayload({
    columns: change ? ["network", "sector", "value", "change"] : ["network", "sector", "value"],
    rows,
    encoding: { x: "sector", series: "network" },
    unit,
    reference: BASE,
  })
}

/** The scorecard form, `change` in percent against the reference. */
export function scorecardPayload(rows: Rows): TablePayload {
  return comparePayload({
    columns: ["indicator", "network", "value", "unit", "change", "better"],
    rows,
    encoding: { x: "network", series: "indicator" },
    reference: BASE,
  })
}
