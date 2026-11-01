import { isRecord } from "@/lib/persisted"
import { isOneOf, isString, isStringList } from "@/workspace/scratch"
import type { ScratchDef } from "@/workspace"

export interface TableState {
  search: string
  offset: number
  sortBy: string
  sortDir: "asc" | "desc"
  hiddenCols: string[]
}

export const TABLE_DEFAULTS: TableState = { search: "", offset: 0, sortBy: "", sortDir: "asc", hiddenCols: [] }

const isOffset = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v)

const GUARDS: { [K in keyof TableState]: (v: unknown) => v is TableState[K] } = {
  search: isString,
  offset: isOffset,
  sortBy: isString,
  sortDir: isOneOf(["asc", "desc"]),
  hiddenCols: isStringList,
}

/** Per-component table state, keyed by component name. Each value keeps only the keys the user changed. */
export const TABLES_SCRATCH: ScratchDef<Record<string, Partial<TableState>>> = {
  initial: {},
  parse(raw) {
    if (!isRecord(raw)) return null
    const out: Record<string, Partial<TableState>> = {}
    for (const [component, value] of Object.entries(raw)) {
      if (!isRecord(value)) return null
      const state: Record<string, unknown> = {}
      for (const key of Object.keys(GUARDS) as (keyof TableState)[]) {
        if (!Object.hasOwn(value, key)) continue
        if (!GUARDS[key](value[key])) return null
        state[key] = value[key]
      }
      out[component] = state as Partial<TableState>
    }
    return out
  },
}
