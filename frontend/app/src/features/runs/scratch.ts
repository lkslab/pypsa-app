import { isBoolean, isOneOf, isString, shape } from "@/workspace/scratch"

const CONFIG_LENSES = ["deviations", "raw"] as const
export type ConfigLens = (typeof CONFIG_LENSES)[number]

export const CONFIG_SCRATCH = shape(
  { lens: "deviations" as ConfigLens, compareId: "" },
  { lens: isOneOf(CONFIG_LENSES), compareId: isString },
)

export const JOBS_SCRATCH = shape(
  { query: "", dimCached: false },
  { query: isString, dimCached: isBoolean },
)

export const EXECUTION_PANELS = ["auto", "closed", "console", "job", "row"] as const
export type ExecutionPanel = (typeof EXECUTION_PANELS)[number]

export const EXECUTION_SCRATCH = shape(
  { panel: "auto" as ExecutionPanel, job: "", row: "" },
  { panel: isOneOf(EXECUTION_PANELS), job: isString, row: isString },
)
export type ExecutionState = {
  panel: ExecutionPanel
  job: string
  row: string
}
