/**
 * The one token source charts are styled from (`chart-tokens.json`): carrier
 * colours and names from the PyPSA-Eur style, and per theme the categorical
 * palette (networks and every non-carrier dimension), the sequential and
 * diverging ramps a heatmap reads, and the ink/muted/grid/axis chrome.
 */
import tokens from "./chart-tokens.json"

export interface CarrierToken {
  niceName: string
  color: string
}

export interface ChartThemeTokens {
  categorical: string[]
  sequential: string[]
  diverging: string[]
  ink: string
  muted: string
  grid: string
  axis: string
}

export const CARRIER_TOKENS: Record<string, CarrierToken> = tokens.carriers

export function chartTheme(isDark: boolean): ChartThemeTokens {
  return isDark ? tokens.dark : tokens.light
}
