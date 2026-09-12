import { describe, expect, it, vi } from "vitest"
import type { ECharts } from "echarts"
import { bindFigure, probeTooltip, type FigureSpec } from "./figure-spec"

const spec = (overrides: Partial<FigureSpec> = {}): FigureSpec => ({
  version: 1,
  option: {
    dataset: [{ id: "ldc" }],
    series: [{ type: "line", name: "solar", datasetId: "ldc" }],
  },
  datasets: {
    ldc: { columns: ["hour", "load"], rows: [[1, 98.2], [2, 97.9]] },
  },
  ...overrides,
})

describe("bindFigure", () => {
  it("fills a dataset entry that has an id and no source", () => {
    const out = bindFigure(spec(), () => undefined)
    expect(out.dataset).toEqual([
      { id: "ldc", source: [["hour", "load"], [1, 98.2], [2, 97.9]] },
    ])
  })

  it("leaves an inline source alone", () => {
    const inline = spec({
      option: {
        dataset: [{ id: "ldc", source: [["x"], [1]] }],
        series: [],
      },
    })
    const out = bindFigure(inline, () => undefined)
    expect(out.dataset).toEqual([{ id: "ldc", source: [["x"], [1]] }])
  })

  it("handles a single-object dataset (not wrapped in an array)", () => {
    const single = spec({
      option: {
        dataset: { id: "ldc" },
        series: [],
      },
    })
    const out = bindFigure(single, () => undefined)
    expect(out.dataset).toEqual({ id: "ldc", source: [["hour", "load"], [1, 98.2], [2, 97.9]] })
  })

  it("throws on an unknown dataset id", () => {
    const bad = spec({ option: { dataset: [{ id: "missing" }], series: [] } })
    expect(() => bindFigure(bad, () => undefined)).toThrow(/missing/)
  })

  it("applies the carrier colour to a series with no colour of its own", () => {
    const out = bindFigure(spec(), (name) => (name === "solar" ? "#f5a623" : undefined))
    const series = (out.series as Array<{ name: string; itemStyle?: { color?: string } }>)[0]
    expect(series.itemStyle?.color).toBe("#f5a623")
  })

  it("does not override a series' own itemStyle.color", () => {
    const owned = spec({
      option: {
        dataset: [{ id: "ldc" }],
        series: [{ type: "line", name: "solar", itemStyle: { color: "#000000" } }],
      },
    })
    const out = bindFigure(owned, () => "#f5a623")
    const series = (out.series as Array<{ itemStyle?: { color?: string } }>)[0]
    expect(series.itemStyle?.color).toBe("#000000")
  })

  it("does not override a series' own top-level color", () => {
    const owned = spec({
      option: {
        dataset: [{ id: "ldc" }],
        series: [{ type: "line", name: "solar", color: "#000000" }],
      },
    })
    const out = bindFigure(owned, () => "#f5a623")
    const series = (out.series as Array<{ color?: string }>)[0]
    expect(series.color).toBe("#000000")
  })

  it("does not override a series' own lineStyle.color", () => {
    const owned = spec({
      option: {
        dataset: [{ id: "ldc" }],
        series: [{ type: "line", name: "solar", lineStyle: { color: "#000000" } }],
      },
    })
    const out = bindFigure(owned, () => "#f5a623")
    const series = (out.series as Array<{ itemStyle?: { color?: string } }>)[0]
    expect(series.itemStyle).toBeUndefined()
  })

  it("does not override a series' own areaStyle.color", () => {
    const owned = spec({
      option: {
        dataset: [{ id: "ldc" }],
        series: [{ type: "line", name: "solar", areaStyle: { color: "#000000" } }],
      },
    })
    const out = bindFigure(owned, () => "#f5a623")
    const series = (out.series as Array<{ itemStyle?: { color?: string } }>)[0]
    expect(series.itemStyle).toBeUndefined()
  })

  it("handles a single-object series (not wrapped in an array)", () => {
    const single = spec({
      option: {
        dataset: [{ id: "ldc" }],
        series: { type: "line", name: "solar" },
      },
    })
    const out = bindFigure(single, (name) => (name === "solar" ? "#f5a623" : undefined))
    const series = out.series as { itemStyle?: { color?: string } }
    expect(series.itemStyle?.color).toBe("#f5a623")
  })

  it("skips a series whose name colorFor does not resolve", () => {
    const out = bindFigure(spec(), () => undefined)
    const series = (out.series as Array<{ itemStyle?: { color?: string } }>)[0]
    expect(series.itemStyle).toBeUndefined()
  })

  it("does not mutate the input spec", () => {
    const input = spec()
    const before = JSON.parse(JSON.stringify(input.option))
    bindFigure(input, (name) => (name === "solar" ? "#f5a623" : undefined))
    expect(input.option).toEqual(before)
  })

  it("aliases rather than deep-clones a dataset's columns/rows into the bound source", () => {
    // Deliberate: bindFigure structuredClones `option`, but reuses the
    // *dataset's* columns/rows arrays by reference (skipping a copy of what
    // can be the bulk of a figure's payload) since nothing here mutates a row
    // or column in place.
    const input = spec()
    const out = bindFigure(input, () => undefined)
    const source = (out.dataset as Array<{ source?: unknown[] }>)[0]?.source
    expect(source?.[0]).toBe(input.datasets.ldc.columns)
    expect(source?.[1]).toBe(input.datasets.ldc.rows[0])
    expect(source?.[2]).toBe(input.datasets.ldc.rows[1])
  })
})

describe("probeTooltip", () => {
  const chart = (dispatchAction: ECharts["dispatchAction"]) => ({ dispatchAction }) as unknown as ECharts

  it("returns null on a healthy chart", () => {
    expect(probeTooltip(chart(vi.fn()))).toBeNull()
  })

  it("hides the tooltip again after a successful probe", () => {
    const dispatchAction = vi.fn()
    probeTooltip(chart(dispatchAction))
    expect(dispatchAction).toHaveBeenNthCalledWith(1, {
      type: "showTip",
      seriesIndex: 0,
      dataIndex: 0,
    })
    expect(dispatchAction).toHaveBeenNthCalledWith(2, { type: "hideTip" })
  })

  it("returns the error message when dispatchAction throws", () => {
    const boom = vi.fn(() => {
      throw new Error("no series at index 0")
    })
    expect(probeTooltip(chart(boom))).toBe("no series at index 0")
  })
})
