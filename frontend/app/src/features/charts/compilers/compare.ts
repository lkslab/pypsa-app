/** What the compare compilers share: the query knobs and the column and member plumbing. */
import type { Schemas } from "@/lib/api/types"
import { columnIndex, distinct, type Frame } from "./series"
import type { TablePayload } from "./types"

/** The query knobs a compare form draws by, read off the typed `CompareQuery`. */
export type CompareKnobs = Pick<Schemas["CompareQuery"], "metric" | "relative" | "curve">

export const NETWORK = "network"
export const CHANGE = "change"
/** The balance metric, whose stacks have no meaningful net. */
export const ENERGY_BALANCE = "energy_balance"

export const PERCENT = "%"

/** The members of the table in the payload's order, skipping those without rows. */
export function memberIds(payload: TablePayload): string[] {
  const present = new Set(distinct(payload.data, NETWORK))
  const ordered = payload.networks.map((network) => network.id).filter((id) => present.has(id))
  return [...ordered, ...[...present].filter((id) => !ordered.includes(id))]
}

/** The frame with its `value` column taken from `source`, so the stacked compilers draw the changes. */
export function valuesFrom(frame: Frame, source: string): Frame {
  const from = columnIndex(frame, source)
  const to = columnIndex(frame, "value")
  return {
    columns: frame.columns,
    rows: frame.rows.map((row) => row.map((cell, i) => (i === to ? row[from] : cell))),
  }
}
