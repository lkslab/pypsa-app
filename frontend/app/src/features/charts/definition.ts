/**
 * A chart as data and its `::chart{...}` directive. `parseChartAttrs`
 * mirrors the backend's `chart_directive` exactly: attrs run `source`, `form`
 * (omitted for a single-form special source), `networks` (compact JSON), `query`
 * (compact JSON, omitted when empty), `facet` (omitted when unset), then the
 * frame attrs.
 */
import { parseAttrs } from "@/lib/directive-attrs"

export interface ChartDefinition {
  source: string
  form?: string | null
  query: Record<string, unknown>
  networks: string[]
  /** The dimension a chart splits into panels: "network" or "carrier". Absent: one panel. */
  facet?: string | null
}

/** The editorial attrs around a chart; none is part of what is drawn. */
export interface ChartFrameAttrs {
  title?: string | null
  subtitle?: string | null
  caption?: string | null
  credit?: string | null
  width?: string | null
}

const FRAME_KEYS = ["title", "subtitle", "caption", "credit", "width"] as const

/** Every named directive attr, in the order the backend writes them: the definition's, then the frame's. */
export const CHART_ATTRS = ["source", "form", "networks", "query", "facet", ...FRAME_KEYS] as const

/**
 * Sources that draw a run's files or the store's tables, not networks; their
 * directive names no `networks`. Mirrors `INPUTS` in the server's chart registry
 * (`services/charts/registry.py`), which `tests/charts/test_definition.py` pins.
 */
export const INPUT_SOURCES: readonly string[] = [
  "emission_history",
  "energy_balance",
  "industry_heat",
  "plant_fleet",
  "resource_map",
  "technology_assumptions",
]

/** Sources with one form, which is their own name; the directive leaves `form` off for them. */
export const SPECIAL_SOURCES: readonly string[] = [
  "sankey",
  "cost_treemap",
  "capacity_map",
  "conversion_graph",
  "conversion_sankey",
  "emissions",
  "resource_map",
  "price_map",
]

/** JSON with every object's keys sorted, so equal definitions share a cache key. */
export function canonicalJSON(value: unknown): string {
  return JSON.stringify(value, (_key, v: unknown) =>
    v && typeof v === "object" && !Array.isArray(v)
      ? Object.fromEntries(Object.entries(v).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0)))
      : v,
  )
}

/** The cache key of a definition; a special's form resolves to its source, so chat and directive share one key. */
export function definitionKey(definition: ChartDefinition): string {
  const special = SPECIAL_SOURCES.includes(definition.source)
  const form = special ? definition.source : definition.form
  return canonicalJSON({ ...definition, form: form ?? undefined, facet: definition.facet ?? undefined })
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
  // An explicit "" stays "": the frame then draws no such field, where null would fall back
  // to the chart's own title. The width is a class name; an empty one is none.
  for (const key of FRAME_KEYS) frame[key] = key === "width" ? attrs[key] || null : (attrs[key] ?? null)
  const fail = (problem: string): ParsedChart => ({ definition: null, problem, frame })

  if (!attrs.source) return fail("no source")
  let networks: unknown = []
  if (attrs.networks) {
    try {
      networks = JSON.parse(attrs.networks)
    } catch {
      return fail("networks is not valid JSON")
    }
    if (!Array.isArray(networks) || !networks.every((n) => typeof n === "string")) {
      return fail("networks is not a list of paths")
    }
  } else if (!INPUT_SOURCES.includes(attrs.source)) {
    return fail("no networks")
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
      ...(attrs.facet ? { facet: attrs.facet } : {}),
    },
    problem: null,
    frame,
  }
}

const DIRECTIVE_LINE = /^::chart\{(.*)\}$/

export type ChartDirectiveParse =
  | { ok: true; attrs: Record<string, string>; definition: ChartDefinition; frame: ChartFrameAttrs }
  | { ok: false; problem: string }

/** Parses one pasted `::chart{...}` line, naming what is missing or malformed. */
export function parseChartDirective(text: string): ChartDirectiveParse {
  const match = DIRECTIVE_LINE.exec(text.trim())
  if (!match) return { ok: false, problem: "not a ::chart{...} directive" }
  const attrs = parseAttrs(match[1])
  const { definition, problem, frame } = parseChartAttrs(attrs)
  if (!definition) return { ok: false, problem: problem ?? "incomplete" }
  return { ok: true, attrs, definition, frame }
}
