/**
 * The theme's chrome on the option, applied by every compiler through `applyTheme`; no ECharts theme is registered.
 */
import type { EChartsOption, MarkLineComponentOption, TooltipComponentOption } from "echarts"
import type { ChartTheme } from "@/lib/registry/chart-tokens"
import { MARK_STROKE_PX } from "../geo-style"

/** The chart face, single-quoted because the SSR gallery writes it into a double-quoted SVG attribute. */
export const CHART_FONT = "'IBM Plex Sans', 'Helvetica Neue', Helvetica, Arial, sans-serif"

/** Font sizes in px and the emphasis weight. */
export const FONT = { text: 11, amount: 9.5, credit: 8.5, emphasis: 500 } as const

/** The ink chrome: stroke widths and lengths in px, the corner radius, and the stack fill opacity. */
export const INK = {
  outline: 1.4,
  mark: MARK_STROKE_PX,
  seam: 0.86,
  edge: 1.5,
  radius: 2,
  halo: 2.5,
  stackOpacity: 0.88,
  tick: 3.6,
  groundInk: 6,
  groundCore: 3.4,
} as const

/** Every text style: the chart font at `size` in `color`, the ink by default. */
export function textStyle(
  theme: ChartTheme,
  size: number = FONT.text,
  color: string = theme.ink,
): { fontFamily: string; fontSize: number; color: string } {
  return { fontFamily: CHART_FONT, fontSize: size, color }
}

/** The option on a transparent ground (the card shows through) with the house text style for every text the parts do not style. */
export function applyTheme(option: EChartsOption, theme: ChartTheme): EChartsOption {
  return { backgroundColor: "transparent", textStyle: textStyle(theme), ...option }
}

export interface AxisChrome {
  axisLabel: ReturnType<typeof textStyle>
  nameTextStyle: ReturnType<typeof textStyle>
  axisLine: { show: boolean; lineStyle?: { color: string; width: number } }
  axisTick: { show: boolean; length?: number; lineStyle?: { color: string; width: number } }
  splitLine: { show: boolean; lineStyle?: { color: string; width: number; type: "solid" } }
}

/** A category or time axis: the ink spine with steel ticks, no grid, muted labels and name. */
export function categoryAxisChrome(theme: ChartTheme): AxisChrome {
  return {
    axisLabel: textStyle(theme, FONT.text, theme.muted),
    nameTextStyle: textStyle(theme, FONT.text, theme.muted),
    axisLine: { show: true, lineStyle: { color: theme.ink, width: INK.outline } },
    axisTick: { show: true, length: INK.tick, lineStyle: { color: theme.steel, width: INK.seam } },
    splitLine: { show: false },
  }
}

/** A value or log axis: the pale solid grid, no line or ticks, muted labels and name. */
export function valueAxisChrome(theme: ChartTheme): AxisChrome {
  return {
    axisLabel: textStyle(theme, FONT.text, theme.muted),
    nameTextStyle: textStyle(theme, FONT.text, theme.muted),
    axisLine: { show: false },
    axisTick: { show: false },
    splitLine: { show: true, lineStyle: { color: theme.pale, width: INK.seam, type: "solid" } },
  }
}

/** The card a tooltip is drawn on: the surface, a steel-light border, the house text. */
export function tooltipCard(theme: ChartTheme): TooltipComponentOption {
  return {
    backgroundColor: theme.surface,
    borderColor: theme.steelLight,
    borderWidth: 1,
    padding: [6, 9],
    textStyle: textStyle(theme),
  }
}

/** A reference line: no symbols, silent, unanimated, muted end label over a surface halo. */
export function markLineStyle(theme: ChartTheme): MarkLineComponentOption {
  return {
    symbol: "none",
    silent: true,
    animation: false,
    lineStyle: { color: theme.muted, width: INK.mark, type: "solid" },
    label: {
      ...textStyle(theme, FONT.text, theme.muted),
      position: "insideEndTop",
      textBorderColor: theme.surface,
      textBorderWidth: INK.halo,
    },
  }
}

/** The strip under a bar chart's baseline: an ink line at zero with a steel-light core, as two mark lines; `horizontal` puts zero on the x axis. */
export function groundStrip(theme: ChartTheme, horizontal = false): MarkLineComponentOption {
  const zero = horizontal ? { xAxis: 0 } : { yAxis: 0 }
  const line = (color: string, width: number) => ({
    ...zero,
    lineStyle: { color, width, type: "solid" as const },
  })
  return {
    symbol: "none",
    silent: true,
    animation: false,
    label: { show: false },
    data: [line(theme.ink, INK.groundInk), line(theme.steelLight, INK.groundCore)],
  }
}

/** A panel title: the house text, medium weight. */
export function titleStyle(theme: ChartTheme): {
  fontFamily: string
  fontSize: number
  fontWeight: number
  color: string
} {
  return { ...textStyle(theme), fontWeight: FONT.emphasis }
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
