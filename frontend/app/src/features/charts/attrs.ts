/**
 * A chart node's attrs read as a definition and a frame, mirroring the backend's `chart_directive`.
 */
import { formatLeafLine } from "@/lib/directive"
import type { ChartDefinition } from "@/lib/api/types"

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
export const CHART_ATTRS = [
  "source",
  "form",
  "networks",
  "files",
  "query",
  "facet",
  "fold",
  "marks",
  ...FRAME_KEYS,
] as const

/** The definition and frame a chart node's attrs carry; `problem` names what keeps them from making one. */
export function definitionFromAttrs(attrs: Record<string, string | null | undefined>): {
  definition: ChartDefinition | null
  problem: string | null
  frame: ChartFrameAttrs
} {
  const frame: ChartFrameAttrs = {}
  for (const key of FRAME_KEYS) frame[key] = attrs[key] || null
  const fail = (problem: string) => ({ definition: null, problem, frame })

  if (!attrs.source) return fail("no source")
  if (!attrs.form) return fail("no form")
  // A file-bound definition carries `files` in place of `networks`.
  const bound = attrs.networks || !attrs.files ? "networks" : "files"
  const raw = attrs[bound]
  if (!raw) return fail("no networks or files")
  let paths: unknown
  try {
    paths = JSON.parse(raw)
  } catch {
    return fail(`${bound} is not valid JSON`)
  }
  if (!Array.isArray(paths) || !paths.every((n) => typeof n === "string")) {
    return fail(`${bound} is not a list of paths`)
  }
  let query: unknown = {}
  if (attrs.query) {
    try {
      query = JSON.parse(attrs.query)
    } catch {
      return fail("query is not valid JSON")
    }
    if (!query || typeof query !== "object" || Array.isArray(query))
      return fail("query is not an object")
  }
  let fold: number | undefined
  if (attrs.fold) {
    fold = Number(attrs.fold)
    if (!Number.isInteger(fold)) return fail("fold is not a number")
  }
  let marks: unknown
  if (attrs.marks) {
    try {
      marks = JSON.parse(attrs.marks)
    } catch {
      return fail("marks is not valid JSON")
    }
    if (!marks || typeof marks !== "object" || Array.isArray(marks))
      return fail("marks is not an object")
  }
  const definition = {
    source: attrs.source,
    form: attrs.form,
    query,
    [bound]: paths,
    ...(attrs.facet ? { facet: attrs.facet } : {}),
    ...(fold !== undefined ? { fold } : {}),
    ...(marks ? { marks } : {}),
  } as ChartDefinition
  return { definition, problem: null, frame }
}

/**
 * The canonical `::chart{...}` line that draws `definition`, the mirror of the backend's `chart_directive`.
 * `networks` (`files` on a file-bound variant), `query` and `marks` are compact JSON.
 */
export function chartDirective(definition: ChartDefinition, frame?: ChartFrameAttrs): string {
  const d = definition as unknown as Record<string, unknown>
  const has = (v: unknown) => (Array.isArray(v) ? v.length > 0 : Boolean(v))
  const named: Record<string, string | undefined> = {
    source: definition.source,
    form: definition.form,
  }
  if (has(d.files)) named.files = JSON.stringify(d.files)
  else named.networks = JSON.stringify(d.networks ?? [])
  const query = (d.query ?? {}) as Record<string, unknown>
  if (Object.keys(query).length) named.query = JSON.stringify(query)
  if (d.facet) named.facet = String(d.facet)
  if (d.fold) named.fold = String(d.fold)
  if (d.marks != null) named.marks = JSON.stringify(d.marks)
  for (const key of FRAME_KEYS) if (frame?.[key]) named[key] = frame[key]
  const attrs: Record<string, string> = {}
  for (const key of CHART_ATTRS) {
    const value = named[key]
    if (value) attrs[key] = value
  }
  return formatLeafLine("chart", attrs)
}
