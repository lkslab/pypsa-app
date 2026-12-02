import { isBoolean, isOneOf, isString, isStringList, shape } from "@/workspace/scratch"

const CONFIG_LENSES = ["deviations", "raw"] as const
export type ConfigLens = (typeof CONFIG_LENSES)[number]

export const CONFIG_SCRATCH = shape(
  { lens: "deviations" as ConfigLens, compareId: "" },
  { lens: isOneOf(CONFIG_LENSES), compareId: isString },
)

const CONSOLE_MODES = ["auto", "open", "closed"] as const
const SHEET_TABS = ["", "summary", "data", "log", "command"] as const

export const EXECUTION_SCRATCH = shape(
  {
    console: "auto" as (typeof CONSOLE_MODES)[number],
    row: "",
    sheet: "" as (typeof SHEET_TABS)[number],
    rules: [] as string[],
    dimCached: false,
  },
  {
    console: isOneOf(CONSOLE_MODES),
    row: isString,
    sheet: isOneOf(SHEET_TABS),
    rules: isStringList,
    dimCached: isBoolean,
  },
)
export type ExecutionState = typeof EXECUTION_SCRATCH.initial
