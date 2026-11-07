import { isBoolean, isOneOf, isString, shape } from "@/workspace/scratch"

const CONFIG_LENSES = ["deviations", "raw"] as const
export type ConfigLens = (typeof CONFIG_LENSES)[number]

export const LOGS_SCRATCH = shape({ query: "", wrap: true }, { query: isString, wrap: isBoolean })

export const CONFIG_SCRATCH = shape(
  { lens: "deviations" as ConfigLens, compareId: "" },
  { lens: isOneOf(CONFIG_LENSES), compareId: isString },
)

export const JOBS_SCRATCH = shape(
  { query: "", dimCached: false },
  { query: isString, dimCached: isBoolean },
)
