/**
 * The one carrier colour and name resolver, for charts and the map alike: the
 * record's own `Carrier` table (the payload's `carriers`, or the network's
 * facets and table) first, then the PyPSA-Eur tokens, then a stable hash.
 */
import { useMemo } from "react"
import type { ComponentDataResponse, NetworkDetail } from "@/lib/api/types"
import { useComponentData, useNetworkDetail } from "@/lib/api/queries"
import { useIsDark } from "@/lib/theme"
import { CARRIER_TOKENS, type CarrierToken } from "./chart-tokens"
import { liftForDark } from "./colour"
import table from "./carrier-names.json"

/** What a record says about a carrier: the `Carrier` table's `color` and `nice_name`, either possibly missing. */
export interface CarrierRecord {
  color?: string | null
  nice_name?: string | null
}

export type CarrierMap = Record<string, CarrierRecord>

/** Deterministic fallback color for carriers without one (hash -> HSL). */
export function hashColor(name: string): string {
  let h = 0
  for (let i = 0; i < name.length; i++) h = (h * 31 + name.charCodeAt(i)) | 0
  const hue = ((h % 360) + 360) % 360
  return `hsl(${hue}, 55%, 50%)`
}

/**
 * matplotlib's one-letter colour shorthands, which pypsa-eur's carrier table carries as they are
 * (`k` on "HVC to air"). The browser cannot parse them, and zrender's gradient interpolation (every
 * sankey link) throws on the unparsed stop, aborting the paint of everything after it.
 */
const MATPLOTLIB_SHORTHANDS: Record<string, string> = {
  b: "blue",
  g: "green",
  r: "red",
  c: "#00bfbf",
  m: "#bf00bf",
  y: "#bfbf00",
  k: "black",
  w: "white",
}

/**
 * The CSS spelling of a record colour, or null when it holds nothing usable: empty, pandas' `nan`
 * or `None`, or a value the browser cannot parse (checked where the runtime has `CSS.supports`, so a
 * matplotlib name like `tab:blue` falls back instead of drawing a broken fill).
 */
export function cssColor(color: unknown): string | null {
  if (typeof color !== "string") return null
  const value = color.trim()
  if (value === "" || value === "nan" || value === "None") return null
  const spelled = Object.hasOwn(MATPLOTLIB_SHORTHANDS, value) ? MATPLOTLIB_SHORTHANDS[value] : value
  if (
    typeof CSS !== "undefined" &&
    typeof CSS.supports === "function" &&
    !CSS.supports("color", spelled)
  )
    return null
  return spelled
}

const CARRIER_SUFFIX = "-Carrier"

/** An id and, when it ends in `-Carrier`, the id without it. */
function candidates(id: string): string[] {
  return id.endsWith(CARRIER_SUFFIX) ? [id, id.slice(0, -CARRIER_SUFFIX.length)] : [id]
}

/**
 * Display names records use, keyed lowercase, to the PyPSA-Eur ids the tokens carry; only names a gallery fixture hits.
 */
export const CARRIER_ALIASES: Record<string, string> = {
  "wind onshore": "onwind",
  "wind offshore": "offwind-ac",
  "hard coal": "coal",
  "brown coal": "lignite",
  "pumped hydro": "PHS",
  "storage hydro": "hydro",
}

const TOKENS_LOWER = new Map(
  Object.entries(CARRIER_TOKENS).map(([id, token]) => [id.toLowerCase(), token]),
)

/** The token for an id: exact, then case-insensitive, then through the alias table. */
function tokenFor(id: string): CarrierToken | undefined {
  const exact = CARRIER_TOKENS[id]
  if (exact) return exact
  const lower = id.toLowerCase()
  const alias = CARRIER_ALIASES[lower]
  return TOKENS_LOWER.get(lower) ?? (alias ? CARRIER_TOKENS[alias] : undefined)
}

interface NameRule {
  pattern: RegExp
  to: string
  dimension?: string
}

const escapeRegExp = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")

/** A rule with a `dimension` matches the whole name on that dimension only; the others match whole words anywhere. */
const NAME_RULES: NameRule[] = table.rules.map(
  (rule: { from: string; to: string; dimension?: string }) => {
    const phrase = escapeRegExp(rule.from)
    const body = rule.dimension ? `^${phrase}$` : `(?<![\\p{L}\\p{N}])${phrase}(?![\\p{L}\\p{N}])`
    return { pattern: new RegExp(body, "giu"), to: rule.to, dimension: rule.dimension }
  },
)

/** `name` without a `-Carrier` suffix, rewritten by the rules of `dimension`, its first letter upper-cased. */
export function displayName(name: string, dimension: string): string {
  let shown = name.trim()
  if (shown.endsWith(CARRIER_SUFFIX)) shown = shown.slice(0, -CARRIER_SUFFIX.length)
  for (const rule of NAME_RULES) {
    if (rule.dimension === undefined || rule.dimension === dimension)
      shown = shown.replace(rule.pattern, () => rule.to)
  }
  return shown.charAt(0).toUpperCase() + shown.slice(1)
}

/**
 * The colour for a carrier id: the record's, else the token's, else a hash of the id, lifted on the dark ground.
 */
export function carrierColor(
  id: string,
  records: Record<string, CarrierRecord>,
  isDark: boolean,
): string {
  const resolve = () => {
    for (const candidate of candidates(id)) {
      const record = cssColor(records[candidate]?.color)
      if (record) return record
      const token = tokenFor(candidate)?.color
      if (token) return token
    }
    return hashColor(candidates(id).at(-1)!)
  }
  const color = resolve()
  return isDark ? liftForDark(color) : color
}

/** The display name for a carrier id: the record's `nice_name`, else the token's, else the id, then `displayName`. */
export function carrierName(
  id: string,
  records: CarrierMap,
  dimension: string = "carrier",
): string {
  const resolve = () => {
    for (const candidate of candidates(id)) {
      const record = records[candidate]?.nice_name
      if (record) return record
      const token = tokenFor(candidate)?.niceName
      if (token) return token
    }
    return candidates(id).at(-1)!
  }
  return displayName(resolve(), dimension)
}

/** The network's carrier records: facets first, each refined by the `Carrier` table where it has a value. */
export function buildCarrierMap(
  network: NetworkDetail | undefined,
  table: ComponentDataResponse | undefined,
): CarrierMap {
  const map: CarrierMap = {}

  const facetCarriers = (network?.facets as { carriers?: Record<string, CarrierRecord> } | null)
    ?.carriers
  if (facetCarriers) {
    for (const [name, info] of Object.entries(facetCarriers)) {
      map[name] = { color: info?.color, nice_name: info?.nice_name }
    }
  }

  if (table) {
    const colorIdx = table.columns.indexOf("color")
    const niceIdx = table.columns.indexOf("nice_name")
    table.index.forEach((name, i) => {
      const row = table.data[i]
      const color = colorIdx >= 0 ? row?.[colorIdx] : undefined
      const nice = niceIdx >= 0 ? row?.[niceIdx] : undefined
      map[name] = {
        color: cssColor(color) ?? map[name]?.color,
        nice_name: typeof nice === "string" && nice !== "" ? nice : map[name]?.nice_name,
      }
    })
  }

  return map
}

/**
 * Carrier colour and name for one network, through the resolver the charts use.
 */
export function useCarrierColors(projectId: string | undefined, path: string | undefined) {
  const { data: network } = useNetworkDetail(projectId, path)

  // Through the shared hook, so the components key shape and the request live in
  // one place. Gating by a missing id is the same convention the other hooks use.
  // inherits keepPreviousData, so switching networks can show the previous
  // one's carrier colors for a frame. Give useComponentData an opt-out if that shows.
  const { data: table } = useComponentData(projectId, path, "Carrier", { limit: 500 })
  const isDark = useIsDark()

  // Memoized: colorFor is a dependency of the map/chart option memos downstream,
  // so a fresh identity here invalidates every one of them on each render.
  return useMemo(() => {
    const map = buildCarrierMap(network, table)
    return {
      carriers: map,
      colorFor: (name: string | null | undefined) => carrierColor(name ?? "unknown", map, isDark),
      nameFor: (name: string) => carrierName(name, map),
    }
  }, [network, table, isDark])
}

const NOTE_REF = /\{(carrier|bus_carrier):([^{}]+)\}/g

/** `note` with its `{carrier:<id>}` and `{bus_carrier:<id>}` tokens replaced by `label(id, dimension)`. */
export function labelNote(note: string, label: (id: string, dimension: string) => string): string {
  return note.replace(NOTE_REF, (_, dimension: string, id: string) => label(id, dimension))
}
