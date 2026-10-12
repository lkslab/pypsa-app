/**
 * The one token source charts are styled from (`chart-tokens.json`): carrier
 * colours and names from the PyPSA-Eur style, and per theme the categorical
 * palette (networks and every non-carrier dimension), the sequential and
 * diverging ramps a heatmap reads, and the ink/muted/grid/axis chrome.
 *
 * Categorical slots 9-12 are overflow colours, not validated as a 12-set for
 * colour-blind contrast; prefer 8 series or fewer.
 */
import type { ChartTheme } from "@/components/chart"
import tokens from "./chart-tokens.json"

export interface CarrierToken {
  niceName: string
  color: string
}

export const CARRIER_TOKENS: Record<string, CarrierToken> = tokens.carriers

export function chartTheme(isDark: boolean): ChartTheme {
  return isDark ? tokens.dark : tokens.light
}
