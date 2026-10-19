/** The `FigureStyle` for one rendered chart: carrier colours from tokens, record, then hash; other dimensions from the palette. */
import type { FigureStyle } from "@/components/chart"
import type { ChartRenderResponse } from "@/lib/api/client"
import { hashColor } from "@/lib/registry/carriers"
import { CARRIER_TOKENS, chartTheme } from "@/lib/registry/chart-tokens"
import { liftForDark } from "@/lib/registry/colour"

/** The dimensions whose values are carrier ids. */
const CARRIER_DIMENSIONS = new Set(["carrier", "bus_carrier"])

const NETWORK_DIMENSION = "network"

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

/**
 * Curated display names, over the tokens' nice names: what a chart calls a
 * bus carrier when the model's id is jargon. The id itself stays in the hover
 * (`tooltipFormatter` prints it after the display name), so nothing is hidden.
 * Keyed lowercase. Extend freely; a name here never changes a colour.
 */
export const DISPLAY_NAMES: Record<string, string> = {
  ac: "Electricity grid",
  dc: "HVDC",
  "low voltage": "Distribution grid",
  "urban central heat": "District heat",
  "urban decentral heat": "Urban building heat",
  "rural heat": "Rural building heat",
  h2: "Hydrogen",
  co2: "CO2",
  "co2 stored": "CO2 stored",
  "co2 sequestered": "CO2 sequestered",
  "process emissions": "Process emissions",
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

/** A raw id made presentable for display: the first letter of each word capitalised, the rest kept. */
function humanize(id: string): string {
  return id.replace(/(^|\s)(\p{L})/gu, (_, space: string, letter: string) => space + letter.toUpperCase())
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
  // Networks colour by their order in the chart, not by when a series is met.
  const networkSlot = (value: string) => {
    const index = chart.networks.findIndex((n) => n.id === value || n.name === value)
    return index < 0 ? undefined : palette[index % palette.length]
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
  const carrierName = (id: string) => {
    for (const candidate of candidates(id)) {
      const curated = DISPLAY_NAMES[candidate.toLowerCase()]
      if (curated) return curated
      const token = tokenFor(candidate)?.niceName
      if (token) return token
      const record = records[candidate]?.nice_name
      if (record) return record
    }
    return humanize(candidates(id).at(-1)!)
  }

  return {
    theme,
    colorFor: (name, dimension) => {
      if (dimension === undefined || CARRIER_DIMENSIONS.has(dimension)) return carrierColor(name)
      if (dimension === NETWORK_DIMENSION) return networkSlot(name) ?? slotColor(dimension, name)
      return slotColor(dimension, name)
    },
    nameFor: (name, dimension) => {
      if (dimension === NETWORK_DIMENSION) return networkNames.get(name) ?? name
      if (dimension === undefined || CARRIER_DIMENSIONS.has(dimension)) return carrierName(name)
      return name
    },
  }
}
