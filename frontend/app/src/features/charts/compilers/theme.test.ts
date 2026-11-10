import { describe, expect, it } from "vitest"
import { chartTheme } from "@/lib/registry/chart-tokens"
import {
  applyTheme,
  categoryAxisChrome,
  CHART_FONT,
  FONT,
  groundStrip,
  INK,
  markLineStyle,
  ramp,
  textStyle,
  titleStyle,
  tooltipCard,
  valueAxisChrome,
} from "./theme"

describe("applyTheme", () => {
  it.each([false, true])("sets a transparent ground and the theme ink (dark: %s)", (isDark) => {
    const theme = chartTheme(isDark)
    const option = applyTheme({ series: [] }, theme)
    expect(option.backgroundColor).toBe("transparent")
    expect(option.textStyle?.color).toBe(theme.ink)
    expect(option.series).toEqual([])
  })
})

describe("font and ink constants", () => {
  it("name the chart face with single quotes and the house sizes and strokes", () => {
    expect(CHART_FONT).toBe("'IBM Plex Sans', 'Helvetica Neue', Helvetica, Arial, sans-serif")
    expect(CHART_FONT).not.toContain('"')
    expect(FONT).toEqual({ text: 11, amount: 9.5, credit: 8.5, emphasis: 500 })
    expect(INK).toEqual({
      outline: 1.4,
      mark: 1.15,
      seam: 0.86,
      edge: 1.5,
      radius: 2,
      halo: 2.5,
      stackOpacity: 0.88,
      tick: 3.6,
      groundInk: 6,
      groundCore: 3.4,
    })
  })
})

describe("textStyle", () => {
  it("is the chart font at 11 in the ink, with size and colour overridable", () => {
    const theme = chartTheme(false)
    expect(textStyle(theme)).toEqual({ fontFamily: CHART_FONT, fontSize: 11, color: theme.ink })
    expect(textStyle(theme, 9.5, theme.muted)).toEqual({
      fontFamily: CHART_FONT,
      fontSize: 9.5,
      color: theme.muted,
    })
  })

  it("is set at the root by applyTheme, and titles are medium weight at 11", () => {
    const theme = chartTheme(true)
    expect(applyTheme({}, theme).textStyle).toEqual(textStyle(theme))
    expect(titleStyle(theme)).toEqual({
      fontFamily: CHART_FONT,
      fontSize: 11,
      fontWeight: 500,
      color: theme.ink,
    })
  })
})

describe("axis chrome", () => {
  it("gives a category or time axis the spine and ticks and no grid", () => {
    const theme = chartTheme(true)
    const chrome = categoryAxisChrome(theme)
    expect(chrome.axisLine).toEqual({ show: true, lineStyle: { color: theme.ink, width: 1.4 } })
    expect(chrome.axisTick).toMatchObject({ length: 3.6, lineStyle: { color: theme.steel } })
    expect(chrome.splitLine).toEqual({ show: false })
    expect(chrome.axisLabel).toMatchObject({ color: theme.muted, fontSize: 11 })
    expect(chrome.nameTextStyle).toMatchObject({ color: theme.muted, fontSize: 11 })
  })

  it("gives a value or log axis the pale solid grid and no line or ticks", () => {
    const theme = chartTheme(false)
    const chrome = valueAxisChrome(theme)
    expect(chrome.axisLine).toEqual({ show: false })
    expect(chrome.axisTick).toEqual({ show: false })
    expect(chrome.splitLine).toEqual({
      show: true,
      lineStyle: { color: theme.pale, width: 0.86, type: "solid" },
    })
    expect(chrome.axisLabel).toMatchObject({ color: theme.muted, fontSize: 11 })
    expect(chrome.nameTextStyle).toMatchObject({ color: theme.muted, fontSize: 11 })
  })
})

describe("tooltipCard", () => {
  it("is the surface card with a steel-light border, padded 6 by 9", () => {
    const theme = chartTheme(false)
    expect(tooltipCard(theme)).toMatchObject({
      backgroundColor: theme.surface,
      borderColor: theme.steelLight,
      borderWidth: 1,
      padding: [6, 9],
      textStyle: textStyle(theme),
    })
  })
})

describe("markLineStyle and groundStrip", () => {
  it("draws a silent, unanimated, symbol-less 1.15 line with a muted haloed end label", () => {
    const theme = chartTheme(false)
    expect(markLineStyle(theme)).toMatchObject({
      symbol: "none",
      silent: true,
      animation: false,
      lineStyle: { width: 1.15 },
      label: { position: "insideEndTop", color: theme.muted, textBorderColor: theme.surface },
    })
  })

  it("is an ink line at zero with a steel-light core, on the value axis of the orientation", () => {
    const theme = chartTheme(false)
    const strip = groundStrip(theme)
    expect(strip.data).toEqual([
      { yAxis: 0, lineStyle: { color: theme.ink, width: 6, type: "solid" } },
      { yAxis: 0, lineStyle: { color: theme.steelLight, width: 3.4, type: "solid" } },
    ])
    expect(strip).toMatchObject({ symbol: "none", silent: true, animation: false })
    expect(groundStrip(theme, true).data?.[0]).toMatchObject({ xAxis: 0 })
  })
})

describe("ramp", () => {
  it("is the sequential ramp, or the diverging one across zero", () => {
    const theme = chartTheme(false)
    expect(ramp(theme, false)).toBe(theme.sequential)
    expect(ramp(theme, true)).toBe(theme.diverging)
  })
})
