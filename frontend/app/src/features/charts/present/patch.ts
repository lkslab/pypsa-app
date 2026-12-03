/** The `echarts` patch, filtered like the backend's `check_patch` but dropping refusals instead of raising. */

import type { EChartsOption } from "echarts"
import allowlist from "@backend-schemas/echarts_allowlist.json"

type Json = unknown
type Obj = Record<string, unknown>
type Rule = string | { enum: string[] }

const NAMED_COLOURS = new Set<string>(allowlist.named_colors)
const REFUSED_KEYS = new Set<string>(allowlist.refused_keys)
const REFUSED_ROOTS = new Set<string>(allowlist.refused_roots)
const SINGLE_OR_LIST = new Set<string>(allowlist.single_or_list)
const PATHS = allowlist.paths as Record<string, Rule>
const MATCH_KEY = allowlist.match.series

const NUM = String.raw`\s*[+-]?(?:\d+\.?\d*|\.\d+)%?\s*`
const COLOUR_RE = new RegExp(
  String.raw`^(?:#(?:[0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})|(?:rgb|hsl)a?\(${NUM}(?:,${NUM}){2,3}\))$`,
  "i",
)

const isObj = (v: Json): v is Obj => typeof v === "object" && v !== null && !Array.isArray(v)
const isColour = (v: string) => NAMED_COLOURS.has(v.toLowerCase()) || COLOUR_RE.test(v)

function leafOk(rule: Rule, value: Json): boolean {
  if (typeof rule === "object") return typeof value === "string" && rule.enum.includes(value)
  if (rule === "number") return typeof value === "number" && Number.isFinite(value)
  if (rule === "boolean") return typeof value === "boolean"
  if (rule === "color") return typeof value === "string" && isColour(value)
  return typeof value === "string"
}

function hasRefusedSubstring(value: string): boolean {
  const lower = value.toLowerCase()
  return allowlist.refused_substrings.some((bad) => lower.includes(bad))
}

/** The part of `node` the allowlist accepts, or `undefined` when nothing is left. */
function filterNode(
  node: Json,
  concrete: string,
  norm: string,
  dropped: string[],
): Json | undefined {
  const container = isObj(node)
    ? Object.keys(node).length > 0
    : Array.isArray(node) && node.length > 0
  if (!container) {
    if (typeof node === "string" && hasRefusedSubstring(node)) return void dropped.push(concrete)
    const rule = Object.hasOwn(PATHS, norm) ? PATHS[norm] : undefined
    if (rule === undefined || !leafOk(rule, node)) return void dropped.push(concrete)
    return node
  }

  if (Array.isArray(node)) {
    const out: Json[] = []
    node.forEach((value, i) => {
      const path = `${concrete}[${i}]`
      const kept = filterNode(value, path, `${norm}[]`, dropped)
      // Axes match by index, so a refused entry keeps its slot.
      if (kept !== undefined) out.push(kept)
      else if (SINGLE_OR_LIST.has(concrete)) out.push({})
    })
    return out.length > 0 ? out : undefined
  }

  const out: Obj = {}
  for (const [key, value] of Object.entries(node as Obj)) {
    const path = concrete ? `${concrete}.${key}` : key
    if (REFUSED_KEYS.has(key) || REFUSED_ROOTS.has(path)) {
      dropped.push(path)
      continue
    }
    const kept = filterNode(value, path, norm ? `${norm}.${key}` : key, dropped)
    if (kept !== undefined) out[key] = kept
  }
  return Object.keys(out).length > 0 ? out : undefined
}

/** Drop what the allowlist refuses; `dropped` holds the backend's concrete paths. */
export function filterPatch(patch: unknown): { kept: Record<string, unknown>; dropped: string[] } {
  const dropped: string[] = []
  if (!isObj(patch) || Object.keys(patch).length === 0) return { kept: {}, dropped }

  // An axis given as one object counts as the list's first entry.
  const root: Obj = {}
  for (const [key, value] of Object.entries(patch)) {
    root[key] = SINGLE_OR_LIST.has(key) && isObj(value) ? [value] : value
  }

  // A series needs a string name to be matched; without one the whole entry goes.
  const series = root.series
  if (Array.isArray(series)) {
    root.series = series.map((entry, i) => {
      if (isObj(entry) && typeof entry[MATCH_KEY] === "string") return entry
      dropped.push(`series[${i}]`)
      return null
    })
  }

  const filtered = filterNode(root, "", "", dropped)
  const kept = (isObj(filtered) ? filtered : {}) as Obj
  if (Array.isArray(kept.series)) {
    // An entry whose name was itself refused has nothing to match on.
    kept.series = kept.series.filter(
      (entry) => isObj(entry) && typeof entry[MATCH_KEY] === "string",
    )
  }
  return { kept, dropped: [...new Set(dropped)] }
}

function merge(target: Obj, patch: Obj): void {
  for (const [key, value] of Object.entries(patch)) {
    const current = target[key]
    if (isObj(value) && isObj(current)) merge(current, value)
    else target[key] = value
  }
}

/** Merge `patch` into the entries of an option field that is one object or a list. */
function mergeEntries(current: Json, patch: Json[], every: boolean): void {
  const entries = Array.isArray(current) ? current : [current]
  patch.forEach((entry, i) => {
    if (!isObj(entry)) return
    const targets = every ? entries : [entries[i]]
    for (const target of targets) if (isObj(target)) merge(target, entry)
  })
}

/** A deep copy of `option` that shares anything but plain objects and arrays. */
export function cloneOption<T>(option: T): T {
  if (Array.isArray(option)) return option.map(cloneOption) as T
  if (isObj(option) && Object.getPrototypeOf(option) === Object.prototype) {
    const out: Obj = {}
    for (const [key, value] of Object.entries(option)) out[key] = cloneOption(value)
    return out as T
  }
  return option
}

/** The option with the allowlisted part of `patch` merged over a clone of it. */
export function applyPatch(
  option: EChartsOption,
  patch: Record<string, unknown> | null | undefined,
): EChartsOption {
  const out = cloneOption(option) as Obj
  if (!patch) return out as EChartsOption
  const { kept } = filterPatch(patch)

  for (const [key, value] of Object.entries(kept)) {
    if (key === "series") {
      const existing = out.series
      const list = Array.isArray(existing) ? existing : isObj(existing) ? [existing] : []
      for (const entry of value as Obj[]) {
        const target = list.find((s) => isObj(s) && s[MATCH_KEY] === entry[MATCH_KEY])
        if (isObj(target)) merge(target, entry)
      }
    } else if (SINGLE_OR_LIST.has(key)) {
      if (out[key] !== undefined) mergeEntries(out[key], value as Json[], false)
    } else if (key === "grid") {
      const grid = out.grid
      if (grid === undefined) out.grid = value
      else if (isObj(value)) mergeEntries(grid, [value], true)
    } else if (isObj(value) && isObj(out[key])) {
      merge(out[key] as Obj, value)
    } else {
      out[key] = value
    }
  }
  return out as EChartsOption
}
