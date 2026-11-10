/**
 * The colours and display names one rendered chart draws with, carriers through the registry resolver.
 */
import type { ChartRenderResponse } from "@/lib/api/types"
import { carrierColor, carrierName } from "@/lib/registry/carriers"
import { chartTheme, type ChartTheme } from "@/lib/registry/chart-tokens"

export interface ChartStyle {
  theme: ChartTheme
  /** The colour for a raw id of `dimension` (`carrier`, `network`, `member`, `total`, ...). */
  colorFor(id: string, dimension: string): string
  /** The display name for a raw id of `dimension`; the id itself when nothing names it better. */
  nameFor(id: string, dimension: string): string
}

const CARRIER_DIMENSIONS = new Set(["carrier", "bus_carrier"])
/** Whether ids of `dimension` are carriers, which have colours of their own. */
export const isCarrierDimension = (dimension: string): boolean => CARRIER_DIMENSIONS.has(dimension)
const NETWORK = "network"
/** The dimension of a chart split on nothing: one series, the first palette colour. */
const TOTAL = "total"

export function chartStyle(
  payload: Pick<ChartRenderResponse, "carriers" | "networks">,
  isDark: boolean,
): ChartStyle {
  const theme = chartTheme(isDark)
  const records = payload.carriers ?? {}
  const palette = theme.categorical
  const slots = new Map<string, number>()
  const slotColor = (dimension: string, id: string) => {
    const key = `${dimension}\u0000${id}`
    if (!slots.has(key)) slots.set(key, slots.size)
    return palette[slots.get(key)! % palette.length]
  }
  return {
    theme,
    colorFor(id, dimension) {
      if (isCarrierDimension(dimension)) return carrierColor(id, records, isDark)
      if (dimension === TOTAL) return palette[0]
      if (dimension === NETWORK) {
        const index = payload.networks.findIndex((network) => network.id === id)
        if (index >= 0) return palette[index % palette.length]
      }
      return slotColor(dimension, id)
    },
    nameFor(id, dimension) {
      if (isCarrierDimension(dimension)) return carrierName(id, records, dimension)
      if (dimension === NETWORK)
        return payload.networks.find((network) => network.id === id)?.name ?? id
      return id
    },
  }
}
