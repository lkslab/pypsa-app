import { describe, expect, it } from "vitest"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { compileChart } from "./index"
import { compileOptions, fixture, one, seriesOf, tableFixture } from "./test-fixtures"
import type { Encoding, TablePayload } from "./types"

describe("compileHeatmap", () => {
  it("pivots rows to cells and diverges symmetrically once values cross zero", () => {
    const payload = fixture("attribute.heatmap")
    const { option, height } = compileChart(payload, compileOptions(payload, true))
    const map = one(option.visualMap, "visualMap")
    if (map.type !== "continuous") throw new Error("expected a continuous visualMap")
    expect(map.min).toBe(-(map.max ?? 0))
    expect("calculable" in map && map.calculable).toBe(false)
    expect(map.max).toBeGreaterThan(0)
    expect(map.inRange?.color).toEqual(chartTheme(true).diverging)
    expect(map.textStyle?.color).toBe(chartTheme(true).muted)
    // ECharts prints the high end first; the box is centred under the plot, not the canvas.
    expect(map.text).toHaveLength(2)
    const [highEnd, lowEnd] = map.text as string[]
    expect(highEnd).toMatch(/MW$/)
    expect(lowEnd).toMatch(/^-.*MW$/)
    const grid = one(option.grid, "grid")
    const plotMid =
      Number(grid.left) +
      (compileOptions(payload, true).width - Number(grid.left) - Number(grid.right)) / 2
    const barBox = 140 + (highEnd.length + lowEnd.length) * 7 + 2 * 10
    expect(Number(map.left) + barBox / 2).toBeCloseTo(plotMid, 0)
    expect(typeof map.formatter === "function" && map.formatter(1234.5, 0)).toBe("1.23 GW")
    expect(typeof map.formatter === "function" && map.formatter(-32547.6281, 0)).toBe("-32.5 GW")
    const [series] = seriesOf(option)
    if (series.type !== "heatmap") throw new Error("expected a heatmap series")
    expect(series.data?.[0]).toEqual([0, 0, -399.6077327])
    const y = one(option.yAxis, "yAxis")
    const members = y.type === "category" ? y.data : undefined
    expect(members).toHaveLength(4)
    expect(members?.[0]).toBe("Bremen Converter")
    expect(y.inverse).toBe(true)
    // 128 + 28 * 4 = 240, clamped to the minimum.
    expect(height).toBe(240)
  })

  it("lists the rows in the recorded series order", () => {
    const base = tableFixture("attribute.heatmap")
    const encoding: Encoding = { ...base.data.encoding, series_order: ["DC link"] }
    const payload: TablePayload = {
      ...base,
      data: {
        ...base.data,
        encoding,
      },
    }
    const { option } = compileChart(payload, compileOptions(payload, true))
    const y = one(option.yAxis, "yAxis")
    const members = y.type === "category" ? y.data : undefined
    expect(members?.[0]).toBe("DC link")
    expect(members).toHaveLength(4)
  })

  it("shifts the colourbar left on a narrow canvas so its high end stays on the canvas", () => {
    const payload = fixture("attribute.heatmap")
    const barBox = (ends: unknown) =>
      140 + (ends as string[]).reduce((sum, end) => sum + end.length * 7 + 10, 0)
    const at = (width: number) => {
      const { option } = compileChart(payload, compileOptions(payload, true, { width }))
      const map = one(option.visualMap, "visualMap")
      if (map.type !== "continuous") throw new Error("expected a continuous visualMap")
      return { left: Number(map.left), box: barBox(map.text), grid: one(option.grid, "grid") }
    }
    const narrow = at(311)
    expect(narrow.left + narrow.box).toBeLessThanOrEqual(311 - 24)
    expect(narrow.left).toBeGreaterThanOrEqual(8)
    const wide = at(900)
    const plotMid =
      Number(wide.grid.left) + (900 - Number(wide.grid.left) - Number(wide.grid.right)) / 2
    expect(wide.left + wide.box / 2).toBeCloseTo(plotMid, 0)
  })

  it("takes the sequential ramp for one-signed values and dates alone for whole days", () => {
    const whole = fixture("statistics.heatmap")
    if (whole.data.kind !== "table") throw new Error("expected a table")
    const rows = whole.data.rows.filter((row) => typeof row[2] === "number" && row[2] > 0)
    expect(rows.length).toBeGreaterThan(1)
    const payload = { ...whole, data: { ...whole.data, rows } }
    const { option } = compileChart(payload, compileOptions(payload, false))
    const map = one(option.visualMap, "visualMap")
    if (map.type !== "continuous") throw new Error("expected a continuous visualMap")
    expect(map.inRange?.color).toEqual(chartTheme(false).sequential)
    expect(map.min).toBeGreaterThanOrEqual(0)
    const x = one(option.xAxis, "xAxis")
    expect(x.type === "category" && x.data).toEqual(["2015-01-01"])
  })

  it("sorts timestamp steps and shows the hour when days are not whole", () => {
    const payload = fixture("statistics.heatmap")
    if (payload.data.kind !== "table") throw new Error("expected a table")
    const rows = [
      ["gas", "2015-01-02T06:00:00", 2],
      ["gas", "2015-01-01T00:00:00", 1],
      ["wind", "2015-01-01T00:00:00", 3],
    ]
    const shuffled = { ...payload, data: { ...payload.data, rows } }
    const { option } = compileChart(shuffled, compileOptions(shuffled, false))
    const x = one(option.xAxis, "xAxis")
    expect(x.type === "category" && x.data).toEqual(["2015-01-01 00:00", "2015-01-02 06:00"])
    const [series] = seriesOf(option)
    if (series.type !== "heatmap") throw new Error("expected a heatmap series")
    expect(series.data).toEqual([
      [1, 0, 2],
      [0, 0, 1],
      [0, 1, 3],
    ])
  })
})
