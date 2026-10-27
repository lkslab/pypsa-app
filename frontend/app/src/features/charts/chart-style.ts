/** The `FigureStyle` for one rendered chart: carrier colours from tokens, record, then hash; other dimensions from the palette. */
import type { FigureStyle } from "@/components/chart"
import type { ChartRenderResponse } from "@/lib/api/client"
import { displayCarrier } from "@/lib/registry/carrier-names"
import { hashColor } from "@/lib/registry/carriers"
import { CARRIER_TOKENS, chartTheme } from "@/lib/registry/chart-tokens"
import { liftForDark } from "@/lib/registry/colour"

/** The dimensions whose values are carrier ids. */
const CARRIER_DIMENSIONS = new Set(["carrier", "bus_carrier"])

const NETWORK_DIMENSION = "network"
/** The dimension whose values are the sector vocabulary (`sectors.py`), coloured from the theme's `sectors`. */
const SECTOR_DIMENSION = "sector"

function validColor(color: string | null | undefined): color is string {
  return typeof color === "string" && color.trim() !== "" && color !== "nan" && color !== "None"
}


const CARRIER_SUFFIX = "-Carrier"

/** An id and, when it ends in `-Carrier`, the id without it. */
function candidates(id: string): string[] {
  return id.endsWith(CARRIER_SUFFIX) ? [id, id.slice(0, -CARRIER_SUFFIX.length)] : [id]
}

/** Display names that records and datasets use, keyed lowercase, to the PyPSA-Eur ids the tokens carry. */
const ALIASES: Record<string, string> = {
  "wind onshore": "onwind",
  "wind offshore": "offwind-ac",
  "hard coal": "coal",
  "brown coal": "lignite",
  "pumped hydro": "PHS",
  "run of river": "ror",
  "run-of-river": "ror",
  "storage hydro": "hydro",
  "natural gas": "gas",
  "solar pv": "solar",
}

const TOKENS_LOWER = new Map(Object.entries(CARRIER_TOKENS).map(([id, token]) => [id.toLowerCase(), token]))

/** The token for an id: exact, then case-insensitive, then through the alias map. */
function tokenFor(id: string) {
  const exact = CARRIER_TOKENS[id]
  if (exact) return exact
  const lower = id.toLowerCase()
  const alias = ALIASES[lower]
  return TOKENS_LOWER.get(lower) ?? (alias ? CARRIER_TOKENS[alias] : undefined)
}

/** The colour of step `index` of `count` along `ramp`, skipping its palest steps (they vanish on the page). */
export function rampStep(ramp: string[], index: number, count: number): string {
  const usable = ramp.slice(Math.min(2, Math.max(0, ramp.length - count)))
  const at = count <= 1 ? usable.length - 1 : Math.round((index * (usable.length - 1)) / (count - 1))
  return usable[Math.min(usable.length - 1, Math.max(0, at))]!
}

export function chartStyle(chart: Pick<ChartRenderResponse, "networks" | "spec">, isDark: boolean): FigureStyle {
  const theme = chartTheme(isDark)
  const records = chart.spec.carriers ?? {}
  const networkNames = new Map<string, string>()
  chart.networks.forEach((network) => {
    networkNames.set(network.id, network.name)
    networkNames.set(network.name, network.name)
  })
  const palette = theme.categorical
  const slots = new Map<string, number>()
  const slotColor = (dimension: string, value: string) => {
    const key = `${dimension}\u0000${value}`
    if (!slots.has(key)) slots.set(key, slots.size)
    return palette[slots.get(key)! % palette.length]
  }
  // Networks colour by their order in the chart, not by when a series is met;
  // planning horizons in rising order (`spec.ordinal`) step along the sequential ramp.
  const ordinal = chart.spec.ordinal === true && chart.networks.length > 1
  const networkSlot = (value: string) => {
    const index = chart.networks.findIndex((n) => n.id === value || n.name === value)
    if (index < 0) return undefined
    return ordinal ? rampStep(theme.sequential, index, chart.networks.length) : palette[index % palette.length]
  }

  // One lookup for every carrier-shaped colorKey, so a carrier is one colour in every chart.
  const resolveColor = (id: string) => {
    for (const candidate of candidates(id)) {
      const token = tokenFor(candidate)?.color
      if (token) return token
      const record = records[candidate]?.color
      if (validColor(record)) return record
    }
    return hashColor(candidates(id).at(-1)!)
  }
  // A very dark carrier colour (navy demand) vanishes on the dark ground.
  const carrierColor = (id: string) => (isDark ? liftForDark(resolveColor(id)) : resolveColor(id))
  // The token's name, the record's, or the id itself; the naming convention
  // (`carrier-names.json`) letters whichever it is, so a carrier no table
  // knows still reads "District foo pump".
  const plainCarrierName = (id: string) => {
    for (const candidate of candidates(id)) {
      const token = tokenFor(candidate)?.niceName
      if (token) return token
      const record = records[candidate]?.nice_name
      if (record) return record
    }
    return candidates(id).at(-1)!
  }
  const carrierName = (id: string, dimension?: string) => displayCarrier(plainCarrierName(id), dimension)
  const isCarrier = (dimension?: string) => dimension === undefined || CARRIER_DIMENSIONS.has(dimension)

  return {
    theme,
    colorFor: (name, dimension) => {
      if (dimension === undefined || CARRIER_DIMENSIONS.has(dimension)) return carrierColor(name)
      if (dimension === NETWORK_DIMENSION) return networkSlot(name) ?? slotColor(dimension, name)
      // a sector is one hue in every chart; a name outside the vocabulary takes Other's grey
      if (dimension === SECTOR_DIMENSION) return theme.sectors[name] ?? theme.sectors.Other ?? theme.steelLight
      // a spec may style its own categories (an input layer's kinds) the way a record styles carriers
      const own = records[name]?.color
      if (validColor(own)) return isDark ? liftForDark(own) : own
      return slotColor(dimension, name)
    },
    nameFor: (name, dimension) => {
      if (dimension === NETWORK_DIMENSION) return networkNames.get(name) ?? name
      if (isCarrier(dimension)) return carrierName(name, dimension)
      return records[name]?.nice_name || name
    },
    plainNameFor: (name, dimension) => {
      if (!isCarrier(dimension)) return records[name]?.nice_name || name
      const plain = plainCarrierName(name)
      return plain.charAt(0).toUpperCase() + plain.slice(1)
    },
  }
}
