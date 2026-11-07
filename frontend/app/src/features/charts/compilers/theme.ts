/**
 * The theme's chrome on the option, applied by every compiler through `applyTheme`; no ECharts theme is registered.
 */
import type { EChartsOption } from "echarts"
import type { ChartTheme } from "@/lib/registry/chart-tokens"

/** The option on a transparent ground (the card shows through) with the theme ink for every text the parts do not colour. */
export function applyTheme(option: EChartsOption, theme: ChartTheme): EChartsOption {
  return { backgroundColor: "transparent", textStyle: { color: theme.ink }, ...option }
}

export interface AxisChrome {
  axisLabel: { color: string }
  nameTextStyle: { color: string }
  axisLine: { lineStyle: { color: string } }
  splitLine: { lineStyle: { color: string } }
}

/** Muted tick labels and axis names, the axis line and the grid hairline. */
export function axisChrome(theme: ChartTheme): AxisChrome {
  return {
    axisLabel: { color: theme.muted },
    nameTextStyle: { color: theme.muted },
    axisLine: { lineStyle: { color: theme.axis } },
    splitLine: { lineStyle: { color: theme.grid } },
  }
}

/** A panel title: small, medium weight, in the ink. */
export function titleStyle(theme: ChartTheme): {
  fontSize: number
  fontWeight: number
  color: string
} {
  return { fontSize: 12, fontWeight: 500, color: theme.ink }
}

/** Land a step off the ground, not ECharts' mid-grey, and a hairline border. */
export function landStyle(theme: ChartTheme): {
  areaColor: string
  borderColor: string
  borderWidth: number
} {
  return { areaColor: theme.land, borderColor: theme.landBorder, borderWidth: 0.5 }
}

/** The card ground a treemap's level bands and the gaps between cells take. */
export function groundStyle(theme: ChartTheme): { color: string; borderColor: string } {
  return { color: theme.surface, borderColor: theme.surface }
}

/** The ramp a heatmap's visualMap colours by: sequential, or diverging once the data crosses zero. */
export function ramp(theme: ChartTheme, diverging: boolean): string[] {
  return diverging ? theme.diverging : theme.sequential
}
