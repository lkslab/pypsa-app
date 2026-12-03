/**
 * The committed gallery payloads and typed readers over a compiled option, for the compiler tests only.
 */
import type {
  EChartsOption,
  GridComponentOption,
  LegendComponentOption,
  SeriesOption,
  TitleComponentOption,
  XAXisComponentOption,
  YAXisComponentOption,
} from "echarts"
import type { ChartRenderResponse, NetworkChartDefinition } from "@/lib/api/types"
import { chartPalette } from "../palette"
import type { CompileOptions, TablePayload } from "./types"

const files = import.meta.glob<ChartRenderResponse>("../gallery/fixtures/*.json", {
  eager: true,
  import: "default",
})

/** Every fixture by case name (`statistics.bar`, `capacity_map.capacity_map.scigrid`, ...). */
export const FIXTURES: Record<string, ChartRenderResponse> = Object.fromEntries(
  Object.entries(files).map(([path, payload]) => [
    path.replace(/^.*\//, "").replace(/\.json$/, ""),
    payload,
  ]),
)

export function fixture(name: string): ChartRenderResponse {
  const payload = FIXTURES[name]
  if (!payload) throw new Error(`no fixture named ${name}`)
  return payload
}

/** A network-bound fixture's definition, aimed at `networks` when given. */
export function networkDefinition(name: string, networks?: string[]): NetworkChartDefinition {
  const { definition } = fixture(name)
  if (!("networks" in definition)) throw new Error(`${name} is not bound to networks`)
  return networks ? { ...definition, networks } : definition
}

/** A fixture whose data is a table, narrowed for the table compilers. */
export function tableFixture(name: string): TablePayload {
  const payload = fixture(name)
  if (payload.data.kind !== "table") throw new Error(`${name} is not a table`)
  return { ...payload, data: payload.data }
}

/** The object items of a series' data: the named entries, with bare values, pairs and dates left out. */
export function objectItems<T extends object>(
  data: (T | string | number | Date | null | undefined | unknown[])[] | undefined,
): T[] {
  const items: T[] = []
  for (const item of data ?? []) {
    if (item && typeof item === "object" && !Array.isArray(item) && !(item instanceof Date))
      items.push(item)
  }
  return items
}

export const WIDTH = 720

export function compileOptions(
  payload: Pick<ChartRenderResponse, "carriers" | "networks">,
  isDark: boolean,
  extra: Partial<CompileOptions> = {},
): CompileOptions {
  return { width: WIDTH, isDark, palette: chartPalette(payload, isDark), ...extra }
}

/** A component given as one entry; throws on a list or nothing. */
export function one<T>(value: T | T[] | undefined, what: string): T {
  if (value === undefined || Array.isArray(value))
    throw new Error(`expected one ${what}, got ${JSON.stringify(value)}`)
  return value
}

export function list<T>(value: T | T[] | undefined): T[] {
  if (value === undefined) return []
  return Array.isArray(value) ? value : [value]
}

export const seriesOf = (option: EChartsOption): SeriesOption[] => list(option.series)
export const xAxesOf = (option: EChartsOption): XAXisComponentOption[] => list(option.xAxis)
export const yAxesOf = (option: EChartsOption): YAXisComponentOption[] => list(option.yAxis)
export const gridsOf = (option: EChartsOption): GridComponentOption[] => list(option.grid)
export const titlesOf = (option: EChartsOption): TitleComponentOption[] => list(option.title)
export const legendOf = (option: EChartsOption): LegendComponentOption =>
  one(option.legend, "legend")

/** The display names a legend shows: its data run through its formatter. */
export function legendLabels(legend: LegendComponentOption): string[] {
  const formatter = legend.formatter
  if (typeof formatter !== "function") throw new Error("legend has no formatter function")
  return list(legend.data).map((entry) =>
    formatter(typeof entry === "string" ? entry : (entry.name ?? "")),
  )
}

/** The keys that appear anywhere in a plain-data view of the option (functions dropped). */
export function keysIn(value: unknown, found = new Set<string>()): Set<string> {
  if (Array.isArray(value)) value.forEach((entry) => keysIn(entry, found))
  else if (value && typeof value === "object") {
    for (const [key, entry] of Object.entries(value)) {
      found.add(key)
      keysIn(entry, found)
    }
  }
  return found
}

/** Every string value in the option, functions dropped. */
export function stringsIn(value: unknown, found: string[] = []): string[] {
  if (typeof value === "string") found.push(value)
  else if (Array.isArray(value)) value.forEach((entry) => stringsIn(entry, found))
  else if (value && typeof value === "object")
    Object.values(value).forEach((entry) => stringsIn(entry, found))
  return found
}
