import { describe, expect, it } from "vitest"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { compileChart } from "./index"
import { compileOptions, fixture, one, seriesOf } from "./test-fixtures"

describe("compileLine", () => {
  it("draws a time x as iso pairs on a time axis", () => {
    const payload = fixture("attribute.line")
    const { option, height } = compileChart(payload, compileOptions(payload, false))
    expect(one(option.xAxis, "xAxis").type).toBe("time")
    const [series] = seriesOf(option)
    if (series.type !== "line") throw new Error("expected a line series")
    expect(series.data?.[0]).toEqual(["2015-01-01T00:00:00", 0])
    expect(series.showSymbol).toBe(false)
    expect(series.lineStyle?.color).toBe(chartTheme(false).categorical[0])
    expect(height).toBe(360)
    expect(one(option.tooltip, "tooltip").axisPointer?.type).toBe("cross")
  })

  it("draws a category x with aligned values", () => {
    const payload = fixture("statistics.line")
    const { option } = compileChart(payload, compileOptions(payload, false))
    const x = one(option.xAxis, "xAxis")
    expect(x.type).toBe("category")
    if (payload.data.kind !== "table") throw new Error("expected a table")
    expect(x.type === "category" && x.data).toEqual(payload.data.rows.map((row) => row[0]))
    const [series] = seriesOf(option)
    if (series.type !== "line") throw new Error("expected a line series")
    expect(series.data).toHaveLength(3)
    expect(series.areaStyle).toBeUndefined()
  })

  it("stacks areas samesign with a filled area in the series colour", () => {
    const payload = fixture("statistics.area")
    const { option } = compileChart(payload, compileOptions(payload, true))
    const [series] = seriesOf(option)
    if (series.type !== "line") throw new Error("expected a line series")
    expect(series.stack).toBe("total")
    expect(series.stackStrategy).toBe("samesign")
    const theme = chartTheme(true)
    expect(series.areaStyle?.color).toBe(series.itemStyle?.color)
    expect(series.areaStyle?.opacity).toBe(0.88)
    expect(series.lineStyle).toMatchObject({ color: theme.surface, width: 0.86 })
  })
})
