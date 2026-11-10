/**
 * The one token source charts are styled from (`chart-tokens.json`): carrier
 * colours and names from the PyPSA-Eur style, and per theme the categorical
 * palette (networks and every non-carrier dimension), the sequential and
 * diverging ramps a heatmap reads, and the ink/muted chrome.
 *
 * Categorical slots 9-12 are overflow colours, not validated as a 12-set for
 * colour-blind contrast; prefer 8 series or fewer.
 */
import tokens from "./chart-tokens.json"

export interface CarrierToken {
  niceName: string
  color: string
}

/** The theme's chrome and ramps, one block of `chart-tokens.json`. */
export interface ChartTheme {
  categorical: string[]
  sequential: string[]
  diverging: string[]
  ink: string
  muted: string
  /** A map's land fill and its hairline border; the sea is the page ground. */
  land: string
  landBorder: string
  /** The card ground a treemap's level bands and gaps take, so they sit on the page instead of glaring white. */
  surface: string
  /** The steel ramp: a muted mid tone, a lighter one, and the palest fill. */
  steel: string
  steelLight: string
  pale: string
  /** One hue per energy sector, for the sector chrome. */
  sectors: Record<SectorName, string>
}

export type SectorName =
  | "Power"
  | "Heat"
  | "Transport"
  | "Industry"
  | "Hydrogen"
  | "Fuels"
  | "Carbon"
  | "Other"

export const CARRIER_TOKENS: Record<string, CarrierToken> = tokens.carriers

export function chartTheme(isDark: boolean): ChartTheme {
  return isDark ? tokens.dark : tokens.light
}
