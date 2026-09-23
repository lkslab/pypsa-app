import { describe, expect, it } from "vitest"
import { layoutBottomLegends, legendRows } from "./legend-layout"

const HOUSE = { bottom: 0, left: 0, type: "plain", itemWidth: 12, itemHeight: 12, itemGap: 14 }
const names = (n: number) => Array.from({ length: n }, (_, i) => `carrier number ${i}`)

describe("legendRows", () => {
  it("wraps labels into as many rows as the width needs, never fewer", () => {
    expect(legendRows([], 720)).toBe(0)
    expect(legendRows(["onwind", "solar"], 720, HOUSE)).toBe(1)
    // Forty-six carrier names of this length cannot fit on one 720px row.
    const rows = legendRows(names(46), 720, HOUSE)
    expect(rows).toBeGreaterThanOrEqual(6)
    // Half the width, about twice the rows.
    expect(legendRows(names(46), 360, HOUSE)).toBeGreaterThanOrEqual(2 * rows - 1)
  })

  it("never overestimates room: one label wider than the chart still takes one row each", () => {
    expect(legendRows(["a".repeat(200), "b".repeat(200)], 300, HOUSE)).toBe(2)
  })
})

describe("layoutBottomLegends", () => {
  it("lifts every numeric bottom by the legend's height and grows nothing it does not own", () => {
    const option: Record<string, unknown> = {
      legend: { ...HOUSE, data: names(46) },
      grid: [
        { top: 24, bottom: "54%" },
        { top: "54%", bottom: 64 },
      ],
      dataZoom: [
        { type: "slider", bottom: 12 },
        { type: "inside" },
      ],
      geo: { bottom: 8 },
      series: [{ type: "graph", bottom: 8 }, { type: "bar", name: "x" }],
    }
    const extra = layoutBottomLegends(option, (n) => n, 720)
    expect(extra).toBeGreaterThan(100)
    const [top, low] = option.grid as { bottom: unknown }[]
    expect(top.bottom).toBe("54%")
    expect(low.bottom).toBe(64 + extra)
    const [slider, inside] = option.dataZoom as { bottom?: number }[]
    expect(slider.bottom).toBe(12 + extra)
    expect(inside.bottom).toBeUndefined()
    expect((option.geo as { bottom: number }).bottom).toBe(8 + extra)
    const [graph, bar] = option.series as { bottom?: number }[]
    expect(graph.bottom).toBe(8 + extra)
    expect(bar.bottom).toBeUndefined()
  })

  it("takes the names from the series when the legend lists none, and uses display names", () => {
    const option: Record<string, unknown> = {
      legend: {},
      grid: { bottom: 8 },
      series: [
        { type: "bar", name: "onwind" },
        { type: "bar", name: "onwind" },
        { type: "bar", name: "solar" },
      ],
    }
    const short = layoutBottomLegends(structuredClone(option), () => "x", 720)
    const long = layoutBottomLegends(option, () => "a very long display name for this carrier", 200)
    expect(short).toBeGreaterThan(0)
    expect(long).toBeGreaterThan(short)
    expect((option.legend as { type: string; bottom: number }).type).toBe("plain")
    expect((option.legend as { bottom: number }).bottom).toBe(0)
  })

  it("leaves a legend placed at the top alone", () => {
    const option: Record<string, unknown> = {
      legend: [{ top: 0, data: ["a"] }],
      grid: { top: 40, bottom: 8 },
    }
    expect(layoutBottomLegends(option, (n) => n, 720)).toBe(0)
    expect((option.grid as { bottom: number }).bottom).toBe(8)
  })
})
