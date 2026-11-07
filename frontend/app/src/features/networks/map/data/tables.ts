/** The channel tables: one source's values payload joined to its members at a frame. */

import type { SourceValuesResponse } from "@/lib/api/types"
import { frameValues } from "../time/axis"

/** A small per-bus table: one row per (bus, carrier), joined to a single source's values. */
export interface BusTable {
  bus: string[]
  carrier: string[]
  value: (number | null)[]
}

/** A small per-branch table: one row per (component, name), joined to a single source's values. */
export interface BranchTable {
  component: string[]
  name: string[]
  value: (number | null)[]
}

/** A bus table from a values payload at frame `k`, stamping `fallbackCarrier` where the payload has no carrier column. */
export function valuesBusTable(
  values: SourceValuesResponse,
  k: number,
  fallbackCarrier: string,
): BusTable {
  const { members } = values
  return {
    bus: members,
    carrier: values.carrier ?? members.map(() => fallbackCarrier),
    value: frameValues(values, k),
  }
}

/** A branch table from a values payload at frame `k`, throwing on a null component column. */
export function valuesBranchTable(values: SourceValuesResponse, k: number): BranchTable {
  if (values.component === null)
    throw new Error("map values: a branch channel received a payload without a component column")
  return { component: values.component, name: values.members, value: frameValues(values, k) }
}
