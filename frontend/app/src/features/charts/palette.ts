/** The colours and display names one rendered chart draws with. */
import type { ChartRenderResponse } from "@/lib/api/types"
import { carrierColor, carrierName } from "@/lib/registry/carriers"
import { chartTheme, type ChartTheme, type SectorName } from "@/lib/registry/chart-tokens"
import { liftForDark } from "@/lib/registry/colour"

export interface ChartPalette {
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
const SECTOR = "sector"
/** The dimension of a chart split on nothing: one series, the first palette colour. */
const TOTAL = "total"

/** Step `index` of `count` evenly along `ramp`, the first at its start and the last at its end. */
function rampStep(ramp: string[], index: number, count: number): string {
  if (count < 2) return ramp[0]
  return ramp[Math.round((index / (count - 1)) * (ramp.length - 1))]
}

export function chartPalette(
  payload: Pick<ChartRenderResponse, "carriers" | "networks"> &
    Partial<Pick<ChartRenderResponse, "ordinal" | "definition">>,
  isDark: boolean,
): ChartPalette {
  const theme = chartTheme(isDark)
  const records = payload.carriers ?? {}
  const overrides = payload.definition?.style?.colors ?? {}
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
      if (Object.hasOwn(overrides, id)) return isDark ? liftForDark(overrides[id]) : overrides[id]
      if (isCarrierDimension(dimension)) return carrierColor(id, records, isDark)
      if (dimension === TOTAL) return palette[0]
      if (dimension === NETWORK) {
        const index = payload.networks.findIndex((network) => network.id === id)
        if (index >= 0 && payload.ordinal)
          return rampStep(theme.sequential, index, payload.networks.length)
        if (index >= 0) return palette[index % palette.length]
      }
      if (dimension === SECTOR && Object.hasOwn(theme.sectors, id))
        return theme.sectors[id as SectorName]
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
