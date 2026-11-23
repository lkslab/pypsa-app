import { describe, expect, it } from "vitest"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { compileChart } from "./index"
import {
  FIXTURES,
  compileOptions,
  fixture,
  keysIn,
  legendOf,
  legendLabels,
  stringsIn,
} from "./test-fixtures"

const cases = Object.keys(FIXTURES).sort()
/** ECharts' built-in theme name, which no compiled option may carry. */
const BUILTIN_THEME = "dark"

describe("compileChart over the gallery fixtures", () => {
  it("covers every committed fixture", () => {
    expect(cases.length).toBe(30)
  })

  it.each(cases)("compiles %s in light and dark", (name) => {
    for (const isDark of [false, true]) {
      const compiled = compileChart(fixture(name), compileOptions(fixture(name), isDark))
      expect(compiled.height).toBeGreaterThanOrEqual(240)
      expect(compiled.option.backgroundColor).toBe("transparent")
      expect(compiled.option.textStyle?.color).toBe(chartTheme(isDark).ink)
    }
  })

  it.each(cases)("%s carries no theme name and no colorKey", (name) => {
    const { option } = compileChart(fixture(name), compileOptions(fixture(name), true))
    expect(stringsIn(option)).not.toContain(BUILTIN_THEME)
    expect(keysIn(option).has("colorKey")).toBe(false)
    expect(keysIn(option).has("labelKey")).toBe(false)
  })

  it.each(cases)("%s lays out into a given height unchanged", (name) => {
    const payload = fixture(name)
    expect(compileChart(payload, compileOptions(payload, false, { height: 577 })).height).toBe(577)
  })

  it("grows the legend rows, and the height, when the chart is narrow", () => {
    const payload = fixture("statistics.duration_curve")
    const wide = compileChart(payload, compileOptions(payload, false, { width: 1200 }))
    const narrow = compileChart(payload, compileOptions(payload, false, { width: 80 }))
    expect(legendLabels(legendOf(wide.option)).length).toBe(3)
    expect(narrow.height).toBeGreaterThan(wide.height)
  })

  it("refuses a table whose form has no table compiler", () => {
    const payload = fixture("statistics.bar")
    const bad = { ...payload, definition: fixture("sankey.sankey").definition }
    expect(() => compileChart(bad, compileOptions(bad, false))).toThrow(/sankey/)
  })
})
