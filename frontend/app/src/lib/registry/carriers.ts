import { useMemo } from "react"
import type { ComponentDataResponse, NetworkResponse } from "@/lib/api/client"
import { useComponentData, useNetwork } from "@/lib/api/queries"
import { hashColor, staticStyle } from "./style"

export { hashColor }

export interface CarrierInfo {
  color: string
  niceName: string
}

export type CarrierMap = Record<string, CarrierInfo>

function isValidColor(c: unknown): c is string {
  return typeof c === "string" && c.trim() !== "" && c !== "nan" && c !== "None"
}

export function buildCarrierMap(network: NetworkResponse | undefined, table: ComponentDataResponse | undefined): CarrierMap {
  const map: CarrierMap = {}

  const facetCarriers = (network?.facets as { carriers?: Record<string, { color?: string; nice_name?: string }> } | null)
    ?.carriers
  if (facetCarriers) {
    for (const [name, info] of Object.entries(facetCarriers)) {
      map[name] = {
        color: isValidColor(info?.color) ? info.color : hashColor(name),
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
        color: isValidColor(color) ? color : (map[name]?.color ?? hashColor(name)),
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
 * then the static pypsa-eur style, then a hash fallback. Takes only the id, so
 * every panel showing the same network agrees on a carrier's colour — both
 * queries are cached, so no caller pays for the lookup.
 */
export function useCarrierColors(networkId: string | undefined) {
  const { data: network } = useNetwork(networkId)

  // Through the shared hook, so the components key shape and the request live in
  // one place. Gating by a missing id is the same convention the other hooks use.
  // inherits keepPreviousData, so switching networks can show the previous
  // one's carrier colors for a frame. Give useComponentData an opt-out if that shows.
  const { data: table } = useComponentData(networkId, "Carrier", { limit: 500 })

  // Memoized: colorFor is a dependency of the map/chart option memos downstream,
  // so a fresh identity here invalidates every one of them on each render.
  return useMemo(() => {
    const map = buildCarrierMap(network, table)
    return {
      carriers: map,
      colorFor: (name: string | null | undefined) => resolveCarrier(map, name).color,
      nameFor: (name: string) => resolveCarrier(map, name).niceName,
    }
  }, [network, table])
}
