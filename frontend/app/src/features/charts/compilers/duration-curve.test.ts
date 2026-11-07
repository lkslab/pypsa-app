import { describe, expect, it } from "vitest"
import { compileChart } from "./index"
import { compileOptions, fixture, legendLabels, legendOf, one, seriesOf } from "./test-fixtures"

const pairs = (data: unknown): [number, number][] => {
  if (!Array.isArray(data)) throw new Error("expected data pairs")
  return data.map((pair) => {
    if (!Array.isArray(pair) || typeof pair[0] !== "number" || typeof pair[1] !== "number")
      throw new Error("expected a numeric pair")
    return [pair[0], pair[1]]
  })
}

describe("compileDurationCurve", () => {
  it("sorts each series descending over the share of snapshots", () => {
    const payload = fixture("statistics.duration_curve")
    const { option, height } = compileChart(payload, compileOptions(payload, false))
    const x = one(option.xAxis, "xAxis")
    expect(x.type).toBe("value")
    expect(x.name).toBe("Share of snapshots (%)")
    expect(x.min).toBe(0)
    expect(x.max).toBe(100)
    expect(height).toBe(360 + 22)
    const series = seriesOf(option)
    expect(series).toHaveLength(3)
    for (const entry of series) {
      if (entry.type !== "line") throw new Error("expected a line series")
      const points = pairs(entry.data)
      expect(points.length).toBeLessThanOrEqual(500)
      expect(points[0][0]).toBe(0)
      expect(points[points.length - 1][0]).toBe(100)
      for (let i = 1; i < points.length; i++)
        expect(points[i][1]).toBeLessThanOrEqual(points[i - 1][1])
    }
  })

  it("puts every series on the same share grid and names networks", () => {
    const payload = fixture("statistics.duration_curve.multi_network")
    const { option } = compileChart(payload, compileOptions(payload, true))
    const [a, b] = seriesOf(option)
    if (a.type !== "line" || b.type !== "line") throw new Error("expected line series")
    expect(pairs(a.data).map((p) => p[0])).toEqual(pairs(b.data).map((p) => p[0]))
    expect(legendLabels(legendOf(option))).toEqual(["Network A", "Network B"])
  })

  it("refuses a series with nothing to sort", () => {
    const payload = fixture("statistics.duration_curve")
    if (payload.data.kind !== "table") throw new Error("expected a table")
    const empty = {
      ...payload,
      data: { ...payload.data, rows: [["gas", "2015-01-01T00:00:00", null]] },
    }
    expect(() => compileChart(empty, compileOptions(empty, false))).toThrow(/gas/)
  })
})
