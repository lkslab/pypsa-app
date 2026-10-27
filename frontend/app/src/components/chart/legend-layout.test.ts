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
      series: [{ type: "graph", bottom: 8 }, { type: "bar", name: "x" }, { type: "map", map: "sites", bottom: 8 }],
      graphic: [
        { type: "text", role: "credit", bottom: 12 },
        { type: "text", bottom: 12 },
        { type: "group", role: "sizeKey", bottom: 12 },
      ],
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
    const [graph, bar, map] = option.series as { bottom?: number }[]
    expect(graph.bottom).toBe(8 + extra)
    expect(bar.bottom).toBeUndefined()
    // a map series frames its own box like the geo it sits on, so the two stay aligned
    expect(map.bottom).toBe(8 + extra)
    // the map's credit line and size key keep to the map's corners; other graphics stay put
    const [credit, other, key] = option.graphic as { bottom: number }[]
    expect(credit.bottom).toBe(12 + extra)
    expect(other.bottom).toBe(12)
    expect(key.bottom).toBe(12 + extra)
  })

  it("keeps a two-grid energy balance both its grids when the legend wraps", () => {
    // The template's shape: pixel rects, the lower grid anchored to the
    // bottom. The lift moves the lower grid's bottom up by the legend's
    // height and the caller grows the canvas by the same amount, so both
    // grids keep their height. A percentage split would hand the whole
    // lift to the lower grid.
    const height = 460
    const option: Record<string, unknown> = {
      legend: { ...HOUSE, data: names(46) },
      grid: [
        { top: 24, height: 172 },
        { top: 224, bottom: 64 },
      ],
      dataZoom: [{ type: "slider", bottom: 12 }],
      series: names(46).map((name) => ({ type: "line", name })),
    }
    const extra = layoutBottomLegends(option, (n) => n, 400)
    expect(extra).toBeGreaterThan(100)
    const [top, low] = option.grid as { top: number; height?: number; bottom?: number }[]
    const grown = height + extra
    expect(top.height).toBe(172)
    expect(grown - low.top - (low.bottom as number)).toBe(height - 224 - 64)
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

describe("isSlider", () => {
  it("lifts a type-less dataZoom entry like a slider, ECharts' own default", () => {
    const option: Record<string, unknown> = {
      legend: { ...HOUSE, data: names(46) },
      grid: { top: 24, bottom: 64 },
      dataZoom: [{ bottom: 12 }, { type: "inside" }],
      series: [],
    }
    const extra = layoutBottomLegends(option, (n) => n, 360)
    expect(extra).toBeGreaterThan(0)
    const [untyped, inside] = option.dataZoom as { bottom?: number }[]
    expect(untyped.bottom).toBe(12 + extra)
    expect(inside.bottom).toBeUndefined()
  })
})
