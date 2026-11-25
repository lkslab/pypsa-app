import { describe, expect, it } from "vitest"
import { chartTheme } from "@/lib/registry/chart-tokens"
import type { EChartsOption } from "echarts"
import { CHART_FONT, FONT } from "../compilers/theme"
import { colourViolations, houseViolations } from "./invariants"

const theme = chartTheme(false)
const base = { textStyle: { fontFamily: CHART_FONT, fontSize: FONT.text } }
const withZoom = (zoom: object): EChartsOption => ({ ...base, dataZoom: [zoom] }) as EChartsOption

const hexAlpha = (hex: string, alpha: number): string => {
  const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16))
  return `rgba(${r}, ${g}, ${b}, ${alpha})`
}

describe("zoom slider colours", () => {
  it("passes a slider styled from the theme, with alpha", () => {
    const option = withZoom({
      type: "slider",
      borderColor: theme.steelLight,
      fillerColor: hexAlpha(theme.steel, 0.25),
      backgroundColor: "transparent",
      handleStyle: { color: theme.surface, borderColor: theme.steel },
    })
    expect(houseViolations(option, theme)).toEqual([])
  })

  it("flags a slider colour outside the theme", () => {
    const option = withZoom({ type: "slider", fillerColor: "rgba(255, 0, 1, 0.25)" })
    expect(houseViolations(option, theme)).toEqual([
      "dataZoom[0].fillerColor: colour rgba(255, 0, 1, 0.25) is not a theme colour",
    ])
  })
})

describe("colourViolations", () => {
  it("accepts an allowed carrier colour and flags any other", () => {
    const option = {
      series: [{ itemStyle: { color: "#123456" } }, { lineStyle: { color: "#654321" } }],
    }
    expect(colourViolations(option, theme, ["#123456"])).toEqual([
      "option.series[1].lineStyle.color: colour #654321 is not a theme colour",
    ])
  })
})
