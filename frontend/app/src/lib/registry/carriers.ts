import { useMemo } from "react"
import type { ComponentDataResponse, NetworkDetail } from "@/lib/api/client"
import { useComponentData, useNetworkDetail } from "@/lib/api/queries"
import { hashColor, staticStyle } from "./style"
import { displayCarrier } from "./carrier-names"

export { hashColor }

export interface CarrierInfo {
  color: string
  niceName: string
}

export type CarrierMap = Record<string, CarrierInfo>

/**
 * matplotlib's one-letter colour shorthands, which pypsa-eur's carrier table
 * carries as they are (`k` on "HVC to air"). The browser cannot parse them:
 * canvas ignores the fill, and zrender's gradient interpolation, which every
 * sankey link with `color: "gradient"` runs, throws on the unparsed stop on
 * every animation frame, aborting the paint of everything after it.
 */
const MATPLOTLIB_SHORTHANDS: Record<string, string> = {
  b: "blue",
  g: "green",
  r: "red",
  c: "cyan",
  m: "magenta",
  y: "yellow",
  k: "black",
  w: "white",
}

/**
 * The CSS spelling of a carrier colour cell, or null when the cell holds
 * nothing usable: empty, pandas' NaN/None spellings, or a value the browser
 * cannot parse (checked through `CSS.supports` where the runtime has it, so a
 * matplotlib name like `tab:blue` falls back to the hash instead of a broken
 * fill).
 */
export function cssColor(c: unknown): string | null {
  if (typeof c !== "string") return null
  const value = c.trim()
  if (value === "" || value === "nan" || value === "None") return null
  const spelled = MATPLOTLIB_SHORTHANDS[value] ?? value
  if (typeof CSS !== "undefined" && typeof CSS.supports === "function" && !CSS.supports("color", spelled)) {
    return null
  }
  return spelled
}

export function buildCarrierMap(network: NetworkDetail | undefined, table: ComponentDataResponse | undefined): CarrierMap {
  const map: CarrierMap = {}

  const facetCarriers = (network?.facets as { carriers?: Record<string, { color?: string; nice_name?: string }> } | null)
    ?.carriers
  if (facetCarriers) {
    for (const [name, info] of Object.entries(facetCarriers)) {
      map[name] = {
        color: cssColor(info?.color) ?? hashColor(name),
        niceName: info?.nice_name || name,
      }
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
        color: cssColor(color) ?? map[name]?.color ?? hashColor(name),
        niceName: typeof nice === "string" && nice !== "" ? nice : (map[name]?.niceName ?? name),
      }
    })
  }

  return map
}

/**
 * A carrier's colour and display name: the network's own table first, then
 * pypsa-eur's static style (so a session without a focused network still
 * shows pypsa-eur's colours and names), then a hash colour and the id itself.
 */
export function resolveCarrier(map: CarrierMap, name: string | null | undefined): CarrierInfo {
  if (!name) return { color: hashColor("unknown"), niceName: "" }
  const own = map[name]
  if (own) return own
  const fallback = staticStyle(name)
  if (fallback) return fallback
  return { color: hashColor(name), niceName: name }
}

/**
 * Carrier -> {color, niceName}: facets first, refined by the Carrier table,
 * then the static pypsa-eur style, then a hash fallback. Takes the project and
 * path, so every panel showing the same network agrees on a carrier's colour —
 * both queries are cached, so no caller pays for the lookup.
 */
export function useCarrierColors(projectId: string | undefined, path: string | undefined) {
  const { data: network } = useNetworkDetail(projectId, path)

  // Through the shared hook, so the components key shape and the request live in
  // one place. Gating by a missing id is the same convention the other hooks use.
  // inherits keepPreviousData, so switching networks can show the previous
  // one's carrier colors for a frame. Give useComponentData an opt-out if that shows.
  const { data: table } = useComponentData(projectId, path, "Carrier", { limit: 500 })

  // Memoized: colorFor is a dependency of the map/chart option memos downstream,
  // so a fresh identity here invalidates every one of them on each render.
  return useMemo(() => {
    const map = buildCarrierMap(network, table)
    return {
      carriers: map,
      colorFor: (name: string | null | undefined) => resolveCarrier(map, name).color,
      // lettered by the same convention as the charts ("District heat")
      nameFor: (name: string) => displayCarrier(resolveCarrier(map, name).niceName),
    }
  }, [network, table])
}
