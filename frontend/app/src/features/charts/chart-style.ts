/**
 * The `FigureStyle` for one stored chart: carriers colour through the token
 * file, then the record's own colour, then a hash; networks and every other
 * dimension take the theme's categorical palette in first-seen order, so a
 * value keeps its colour for as long as the style lives. Display names come
 * from the same places, networks from the chart's current network names.
 */
import type { FigureStyle } from "@/components/chart"
import type { ChartResponse } from "@/lib/api/client"
import { hashColor } from "@/lib/registry/carriers"
import { CARRIER_TOKENS, chartTheme } from "@/lib/registry/chart-tokens"

/** The dimensions whose values are carrier ids. */
const CARRIER_DIMENSIONS = new Set(["carrier", "bus_carrier"])

const NETWORK_DIMENSION = "network"

function validColor(color: string | null | undefined): color is string {
  return typeof color === "string" && color.trim() !== "" && color !== "nan" && color !== "None"
}

const hex = (id: string) => id.replaceAll("-", "").toLowerCase()

/** An id and, when it ends in `-Carrier`, the id without it. */
function candidates(id: string): string[] {
  return id.endsWith("-Carrier") ? [id, id.slice(0, -"-Carrier".length)] : [id]
}

export function chartStyle(chart: Pick<ChartResponse, "networks" | "spec">, isDark: boolean): FigureStyle {
  const theme = chartTheme(isDark)
  const records = chart.spec.carriers ?? {}
  const networkNames = new Map<string, string>()
  chart.networks.forEach((network) => {
    networkNames.set(hex(network.id), network.name)
    networkNames.set(network.name, network.name)
  })
  const palette = theme.categorical
  const slots = new Map<string, number>()
  const slotColor = (dimension: string, value: string) => {
    const key = `${dimension}\u0000${value}`
    if (!slots.has(key)) slots.set(key, slots.size)
    return palette[slots.get(key)! % palette.length]
  }
  // Networks colour by their order in the chart, not by when a series is met.
  const networkSlot = (value: string) => {
    const index = chart.networks.findIndex((n) => hex(n.id) === hex(value) || n.name === value)
    return index < 0 ? undefined : palette[index % palette.length]
  }

  const carrierColor = (id: string) => {
    for (const candidate of candidates(id)) {
      const token = CARRIER_TOKENS[candidate]?.color
      if (token) return token
      const record = records[candidate]?.color
      if (validColor(record)) return record
    }
    return hashColor(id)
  }
  const carrierName = (id: string) => {
    for (const candidate of candidates(id)) {
      const token = CARRIER_TOKENS[candidate]?.niceName
      if (token) return token
      const record = records[candidate]?.nice_name
      if (record) return record
    }
    return id
  }

  return {
    theme,
    colorFor: (name, dimension) => {
      if (dimension === undefined || CARRIER_DIMENSIONS.has(dimension)) return carrierColor(name)
      if (dimension === NETWORK_DIMENSION) return networkSlot(name) ?? slotColor(dimension, name)
      return slotColor(dimension, name)
    },
    nameFor: (name, dimension) => {
      if (dimension === NETWORK_DIMENSION) return networkNames.get(hex(name)) ?? networkNames.get(name) ?? name
      if (dimension === undefined || CARRIER_DIMENSIONS.has(dimension)) return carrierName(name)
      return name
    },
  }
}
