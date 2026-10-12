import { useMemo } from "react"
import type { ComponentDataResponse, NetworkDetail } from "@/lib/api/client"
import { useComponentData, useNetworkDetail } from "@/lib/api/queries"

export interface CarrierInfo {
  color: string
  niceName: string
}

export type CarrierMap = Record<string, CarrierInfo>

/** Deterministic fallback color for carriers without one (hash -> HSL). */
export function hashColor(name: string): string {
  let h = 0
  for (let i = 0; i < name.length; i++) h = (h * 31 + name.charCodeAt(i)) | 0
  const hue = ((h % 360) + 360) % 360
  return `hsl(${hue}, 55%, 50%)`
}

function isValidColor(c: unknown): c is string {
  return typeof c === "string" && c.trim() !== "" && c !== "nan" && c !== "None"
}

export function buildCarrierMap(network: NetworkDetail | undefined, table: ComponentDataResponse | undefined): CarrierMap {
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
 * Carrier -> {color, niceName}: facets first, refined by the Carrier table, hash
 * fallback. Takes only the project and path, so every panel showing the same network agrees on
 * a carrier's colour — both queries are cached, so no caller pays for the lookup.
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
      colorFor: (name: string | null | undefined) =>
        name && map[name] ? map[name].color : hashColor(name ?? "unknown"),
      nameFor: (name: string) => map[name]?.niceName ?? name,
    }
  }, [network, table])
}
