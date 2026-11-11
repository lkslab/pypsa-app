/**
 * A chart node's attrs read as a definition and a frame, mirroring the backend's `chart_directive`.
 */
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
    networks,
    ...(attrs.facet ? { facet: attrs.facet } : {}),
    ...(fold !== undefined ? { fold } : {}),
    ...(marks ? { marks } : {}),
  } as ChartDefinition
  return { definition, problem: null, frame }
}
