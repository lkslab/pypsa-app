import { describe, expect, it } from "vitest"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { applyTheme, axisChrome, ramp } from "./theme"

describe("applyTheme", () => {
  it.each([false, true])("sets a transparent ground and the theme ink (dark: %s)", (isDark) => {
    const theme = chartTheme(isDark)
    const option = applyTheme({ series: [] }, theme)
    expect(option.backgroundColor).toBe("transparent")
    expect(option.textStyle?.color).toBe(theme.ink)
    expect(option.series).toEqual([])
  })
})

describe("axisChrome", () => {
  it("takes the muted labels and names, the axis line and the grid hairline from the theme", () => {
    const theme = chartTheme(true)
    const chrome = axisChrome(theme)
    expect(chrome.axisLabel.color).toBe(theme.muted)
    expect(chrome.nameTextStyle.color).toBe(theme.muted)
    expect(chrome.axisLine.lineStyle.color).toBe(theme.axis)
    expect(chrome.splitLine.lineStyle.color).toBe(theme.grid)
  })
})

describe("ramp", () => {
  it("is the sequential ramp, or the diverging one across zero", () => {
    const theme = chartTheme(false)
    expect(ramp(theme, false)).toBe(theme.sequential)
    expect(ramp(theme, true)).toBe(theme.diverging)
  })
})
