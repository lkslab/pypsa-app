/**
 * A chart as data and its `::chart{...}` directive. `chartDirective` and `parseChartAttrs`
 * mirror the backend's `chart_directive` exactly: attrs run `source`, `form` (omitted for
 * a special source, whose one form is its own name), `networks` (compact JSON), `query`
 * (compact JSON, omitted when empty), then the frame attrs.
 */
import { formatAttrs } from "@/lib/directive-attrs"

export interface ChartDefinition {
  source: string
  form?: string | null
  query: Record<string, unknown>
  networks: string[]
}

/** The editorial attrs around a chart; none is part of what is drawn. */
export interface ChartFrameAttrs {
  title?: string | null
  subtitle?: string | null
  caption?: string | null
  credit?: string | null
  width?: string | null
}

export const FRAME_KEYS = ["title", "subtitle", "caption", "credit", "width"] as const

/** JSON with every object's keys sorted, so equal definitions share a cache key. */
export function canonicalJSON(value: unknown): string {
  return JSON.stringify(value, (_key, v: unknown) =>
    v && typeof v === "object" && !Array.isArray(v)
      ? Object.fromEntries(Object.entries(v).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0)))
      : v,
  )
}

/** The canonical directive line that draws `definition` in a report. */
export function chartDirective(definition: ChartDefinition, frame: ChartFrameAttrs = {}): string {
  const attrs: Record<string, string> = { source: definition.source }
  if (definition.form && definition.form !== definition.source) attrs.form = definition.form
  attrs.networks = JSON.stringify(definition.networks)
  if (Object.keys(definition.query).length > 0) attrs.query = JSON.stringify(definition.query)
  for (const key of FRAME_KEYS) {
    const value = frame[key]
    if (value) attrs[key] = value
  }
  return `::chart{${formatAttrs(attrs)}}`
}

export interface ParsedChart {
  /** Null when the attrs do not make a definition; `problem` says what is wrong. */
  definition: ChartDefinition | null
  problem: string | null
  frame: ChartFrameAttrs
}

/** The definition and frame a directive's attrs (or a chart node's) carry. */
export function parseChartAttrs(attrs: Record<string, string | null | undefined>): ParsedChart {
  const frame: ChartFrameAttrs = {}
  for (const key of FRAME_KEYS) frame[key] = attrs[key] || null
  const fail = (problem: string): ParsedChart => ({ definition: null, problem, frame })

  if (!attrs.source) return fail("no source")
  let networks: unknown
  try {
    networks = JSON.parse(attrs.networks ?? "")
  } catch {
    return fail(attrs.networks ? "networks is not valid JSON" : "no networks")
  }
  if (!Array.isArray(networks) || !networks.every((n) => typeof n === "string")) {
    return fail("networks is not a list of paths")
  }
  let query: unknown = {}
  if (attrs.query) {
    try {
      query = JSON.parse(attrs.query)
    } catch {
      return fail("query is not valid JSON")
    }
    if (!query || typeof query !== "object" || Array.isArray(query)) return fail("query is not an object")
  }
  return {
    definition: {
      source: attrs.source,
      form: attrs.form || null,
      query: query as Record<string, unknown>,
      networks: networks as string[],
    },
    problem: null,
    frame,
  }
}
