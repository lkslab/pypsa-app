import { describe, expect, it } from "vitest"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { compileChart } from "./index"
import {
  compileOptions,
  fixture,
  gridsOf,
  seriesOf,
  titlesOf,
  xAxesOf,
  yAxesOf,
} from "./test-fixtures"

describe("facets", () => {
  const payload = fixture("statistics.stacked_bar.facet")

  it("draws one grid per panel, titled by the network name, on shared value bounds", () => {
    const { option, height } = compileChart(payload, compileOptions(payload, false))
    expect(gridsOf(option)).toHaveLength(payload.lint.panels)
    expect(titlesOf(option).map((title) => title.text)).toEqual(["Network A", "Network B"])
    expect(
      titlesOf(option).every((title) => title.textStyle?.color === chartTheme(false).ink),
    ).toBe(true)
    const ys = yAxesOf(option)
    expect(ys).toHaveLength(2)
    expect(ys[0].type).toBe("value")
    expect(ys[0].min).toBeDefined()
    expect(ys[0].min).toBe(ys[1].min)
    expect(ys[0].max).toBe(ys[1].max)
    expect(ys[0].min).toBeLessThanOrEqual(0)
    expect(ys[0].name).toBe("MW")
    expect(ys[1].name).toBe("")
    expect(xAxesOf(option).map((axis) => axis.gridIndex)).toEqual([0, 1])
    expect(height).toBe(256 + 8)
  })

  it("suffixes the stacks per panel and binds every series to its grid", () => {
    const { option } = compileChart(payload, compileOptions(payload, true))
    const stacks = seriesOf(option).map((series) =>
      series.type === "bar" ? [series.stack, series.xAxisIndex, series.yAxisIndex] : null,
    )
    expect(stacks).toEqual([
      ["total-0", 0, 0],
      ["total-1", 1, 1],
    ])
  })

  it("lays the panels out into a given height", () => {
    const { option, height } = compileChart(
      payload,
      compileOptions(payload, false, { height: 700 }),
    )
    expect(height).toBe(700)
    const [a, b] = gridsOf(option)
    expect(a.top).toBe(b.top)
    expect(a.height).toBe(b.height)
    expect(a.height).toBe(700 - 8 - 24 - 20 - 12)
  })

  it("panels a time series on a shared time extent, lines faceted by network", () => {
    const line = fixture("attribute.line")
    if (line.data.kind !== "table") throw new Error("expected a table")
    const rows = line.data.rows.flatMap((row, i) => [
      ["network-a", ...row],
      ["network-b", row[0], typeof row[1] === "number" ? row[1] + i : row[1]],
    ])
    const faceted = {
      ...line,
      networks: [
        { id: "network-a", name: "A" },
        { id: "network-b", name: "B" },
      ],
      lint: { ...line.lint, facet: "network", panels: 2 },
      data: {
        ...line.data,
        columns: ["network", ...line.data.columns],
        rows,
        encoding: { ...line.data.encoding, facet: "network" },
      },
    }
    const { option } = compileChart(faceted, compileOptions(faceted, false))
    const xs = xAxesOf(option)
    expect(xs.map((axis) => axis.type)).toEqual(["time", "time"])
    expect(xs[0].min).toBe("2015-01-01T00:00:00")
    expect(xs[0].max).toBe(xs[1].max)
    expect(seriesOf(option).map((series) => series.type)).toEqual(["line", "line"])
  })
})

describe("facets of a duration curve", () => {
  it("keeps every panel's share axis at 0..100 and shares the value axis", () => {
    const base = fixture("statistics.duration_curve.multi_network")
    if (base.data.kind !== "table") throw new Error("expected a table")
    const faceted = {
      ...base,
      lint: { ...base.lint, facet: "network", panels: 2, series: null, series_count: 1 },
      data: { ...base.data, encoding: { ...base.data.encoding, series: null, facet: "network" } },
    }
    const { option } = compileChart(faceted, compileOptions(faceted, false))
    const xs = xAxesOf(option)
    expect(xs.map((axis) => [axis.min, axis.max])).toEqual([
      [0, 100],
      [0, 100],
    ])
    // Two panels sit on one bottom row, so both keep the share-axis title.
    expect(xs.map((axis) => axis.name)).toEqual([
      "Share of snapshots (%)",
      "Share of snapshots (%)",
    ])
    const ys = yAxesOf(option)
    expect(ys[0].min).toBe(ys[1].min)
    expect(ys[0].max).toBe(ys[1].max)
    expect(ys[0].max).toBeGreaterThan(0)
    expect(option.legend).toBeUndefined()
  })
})
