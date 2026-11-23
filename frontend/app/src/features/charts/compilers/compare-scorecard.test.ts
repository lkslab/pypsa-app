import { describe, expect, it } from "vitest"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { houseViolations } from "../gallery/invariants"
import type { CompareKnobs } from "./compare"
import { scorecardPayload } from "./compare-fixtures"
import { compileCompareScorecard, rampAt, scoreOf, textOn } from "./compare-scorecard"
import type { Row } from "./series"
import { compileOptions, seriesOf } from "./test-fixtures"

const KNOBS: CompareKnobs = {
  metric: "system_cost",
  relative: "absolute",
  curve: "duration",
}

const ROWS: Row[] = [
  ["System cost", "m-base", 10, "G€", null, "lower"],
  ["System cost", "m-50", 15, "G€", 50, "lower"],
  ["System cost", "m-150", 9, "G€", -10, "lower"],
  ["Renewable share", "m-base", 40, "%", null, "higher"],
  ["Renewable share", "m-50", 60, "%", 50, "higher"],
  ["Renewable share", "m-150", 38, "%", -5, "higher"],
  ["Hydrogen production", "m-base", 2, "TWh", null, "none"],
  ["Hydrogen production", "m-50", 3, "TWh", 50, "none"],
]

describe("compileCompareScorecard", () => {
  const compile = (isDark = false) => {
    const payload = scorecardPayload(ROWS)
    return compileCompareScorecard(payload, KNOBS, compileOptions(payload, isDark))
  }

  it("puts members across and indicators down, in row order", () => {
    const { option } = compile()
    expect(option.xAxis).toMatchObject({ data: ["m-base", "m-50", "m-150"] })
    expect(option.yAxis).toMatchObject({
      data: ["System cost", "Renewable share", "Hydrogen production"],
      inverse: true,
    })
  })

  it("letters each cell with its scaled value and unit", () => {
    const [scored] = seriesOf(compile().option)
    const label = (scored as { label: { formatter: (p: { dataIndex: number }) => string } }).label
    expect(label.formatter({ dataIndex: 0 })).toBe("10 G€")
    expect(label.formatter({ dataIndex: 4 })).toBe("60 %")
  })

  it("scores a change on a diverging map clamped at plus and minus 20, flipped for lower is better", () => {
    expect(scoreOf(50, "higher")).toBe(20)
    expect(scoreOf(-50, "higher")).toBe(-20)
    expect(scoreOf(5, "lower")).toBe(-5)
    expect(scoreOf(-50, "lower")).toBe(20)
    expect(scoreOf(null, "lower")).toBe(0)
    const { option } = compile()
    const [ramp, hidden] = option.visualMap as object[]
    expect(ramp).toMatchObject({ min: -20, max: 20, dimension: 2, seriesIndex: 0 })
    expect(hidden).toMatchObject({ show: false, seriesIndex: 1 })
    const [scored] = seriesOf(option)
    const scores = (scored.data as { value: number[] }[]).map((d) => d.value[2])
    // Cost up 50 % is bad (-20), cost down 10 % is good (+10), a higher share is good.
    expect(scores).toEqual([0, -20, 10, 0, 20, -5])
  })

  it("fills indicators with no better side with the muted grey, outside the ramp", () => {
    const { option } = compile()
    const [, none] = seriesOf(option)
    const theme = chartTheme(false)
    const items = none.data as { itemStyle: { color: string }; label: { color: string } }[]
    expect(items).toHaveLength(2)
    items.forEach((item) => {
      expect(item.itemStyle.color).toBe(theme.pale)
      expect(item.label.color).toBe(theme.ink)
    })
  })

  it.each([false, true])("picks each cell's text from its fill (dark: %s)", (isDark) => {
    const theme = chartTheme(isDark)
    const ramp = [...theme.diverging].reverse()
    const [scored] = seriesOf(compile(isDark).option)
    const items = scored.data as { value: number[]; label: { color: string } }[]
    items.forEach((item) =>
      expect(item.label.color).toBe(textOn(rampAt(ramp, item.value[2]), theme)),
    )
    // Light text on the darkest fills, dark text on the palest, in either mode.
    const lum = (hex: string) => {
      const n = Number.parseInt(hex.slice(1), 16)
      return ((n >> 16) & 255) + ((n >> 8) & 255) + (n & 255)
    }
    for (const end of [ramp[0], ramp[ramp.length - 1]]) {
      const text = textOn(end, theme)
      expect(Math.abs(lum(text) - lum(end))).toBeGreaterThan(300)
    }
    expect(lum(textOn(ramp[3], theme)) - lum(ramp[3])).not.toBe(0)
    const first = (scored as { label: { fontWeight?: string } }).label
    expect(first.fontWeight).toBe("normal")
  })

  it("left-aligns the legend like the house legend", () => {
    const [ramp] = compile().option.visualMap as { left: number }[]
    expect(ramp.left).toBeLessThanOrEqual(8)
  })

  it("names the change against the reference in the tooltip", () => {
    const { option } = compile()
    const tooltip = (option.tooltip as { formatter: (p: unknown) => string }).formatter
    const html = tooltip({ seriesIndex: 0, dataIndex: 1 })
    expect(html).toContain("System cost")
    expect(html).toContain("vs Base")
    expect(html).toContain("(+50.0%)")
  })

  it.each([false, true])("keeps the house style (dark: %s)", (isDark) => {
    expect(houseViolations(compile(isDark).option, chartTheme(isDark))).toEqual([])
  })
})
