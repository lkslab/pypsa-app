import { describe, expect, it } from "vitest"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { compileChart } from "./index"
import {
  compileOptions,
  fixture,
  gridsOf,
  seriesOf,
  tableFixture,
  titlesOf,
  xAxesOf,
  yAxesOf,
} from "./test-fixtures"
import type { Encoding, TablePayload } from "./types"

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
    expect(ys[0].name).toBe("GW")
    expect(ys[1].name).toBe("")
    expect(xAxesOf(option).map((axis) => axis.gridIndex)).toEqual([0, 1])
    expect(height).toBe(256 + 8)
  })

  it("keeps the recorded x and series orders in every panel", () => {
    const base = tableFixture("statistics.stacked_bar.facet")
    const rows = ["network-a", "network-b"].flatMap((network) =>
      ["a", "b"].flatMap((x) => [
        [network, x, "wind", 1],
        [network, x, "solar", 2],
      ]),
    )
    const encoding: Encoding = {
      ...base.data.encoding,
      x: "x",
      series: "carrier",
      series_order: ["solar", "wind"],
      x_order: ["b", "a"],
    }
    const ordered: TablePayload = {
      ...base,
      data: {
        ...base.data,
        columns: ["network", "x", "carrier", "value"],
        rows,
        encoding,
      },
    }
    const { option } = compileChart(ordered, compileOptions(ordered, false))
    const names = seriesOf(option).map((series) => series.name)
    expect(names).toEqual(["solar", "wind", "solar", "wind"])
    expect(xAxesOf(option).map((axis) => (axis as { data?: unknown }).data)).toEqual([
      ["b", "a"],
      ["b", "a"],
    ])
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

describe("facets of different magnitudes", () => {
  it("labels every panel's ticks on the one scale the visible unit names", () => {
    const base = fixture("statistics.stacked_bar.facet")
    if (base.data.kind !== "table") throw new Error("expected a table")
    const rows = [
      ["network-a", "gas", 1500],
      ["network-a", "wind", 500],
      ["network-b", "gas", 500],
      ["network-b", "wind", 100],
    ]
    const payload = { ...base, data: { ...base.data, rows } }
    const { option } = compileChart(payload, compileOptions(payload, false))
    const [a, b] = yAxesOf(option)
    const label = (axis: typeof a, value: number) => {
      const formatter = (axis.axisLabel as { formatter: (value: number) => string }).formatter
      return formatter(value)
    }
    expect(a.name).toBe("GW")
    expect(b.name).toBe("")
    expect([500, 1000, 1500].map((v) => label(a, v))).toEqual(["0.5", "1", "1.5"])
    expect([500, 1000, 1500].map((v) => label(b, v))).toEqual(["0.5", "1", "1.5"])
  })

  it("takes the scale from the data extent, not the rounded-up bounds", () => {
    const base = fixture("statistics.stacked_bar.facet")
    if (base.data.kind !== "table") throw new Error("expected a table")
    const rows = [
      ["network-a", "gas", 600],
      ["network-a", "wind", 380],
      ["network-b", "gas", 100],
      ["network-b", "wind", 100],
    ]
    const payload = { ...base, data: { ...base.data, rows } }
    const { option } = compileChart(payload, compileOptions(payload, false))
    expect(yAxesOf(option)[0].name).toBe("MW")
  })

  it("widens the shared bounds to a reference value above every panel", () => {
    const base = fixture("statistics.stacked_bar.facet")
    if (base.data.kind !== "table") throw new Error("expected a table")
    const rows = [
      ["network-a", "gas", 300],
      ["network-b", "gas", 200],
    ]
    const encoding: Encoding = {
      ...base.data.encoding,
      reference_lines: [{ value: 500, axis: "primary", orientation: "horizontal" }],
    }
    const payload = { ...base, data: { ...base.data, rows, encoding } }
    const { option } = compileChart(payload, compileOptions(payload, false))
    for (const axis of yAxesOf(option)) expect(Number(axis.max)).toBeGreaterThanOrEqual(500)
  })
})

describe("facets of lone bars", () => {
  const base = fixture("statistics.stacked_bar.facet")
  if (base.data.kind !== "table") throw new Error("expected a table")
  const table = (rows: (string | number)[][], extra: object = {}) => ({
    ...base,
    definition: { ...base.definition, form: "bar" } as typeof base.definition,
    data: { ...base.data, rows, ...extra },
  })
  const labelOf = (item: unknown) => (item as { label?: { formatter?: unknown } }).label

  it("letters every panel's value labels on the shared axis scale", () => {
    const payload = table([
      ["network-a", "gas", 5000],
      ["network-b", "gas", 800],
    ])
    const { option } = compileChart(payload, compileOptions(payload, false))
    const [a, b] = seriesOf(option)
    const text = (item: unknown, value: number) => {
      const format = labelOf(item)?.formatter
      if (typeof format !== "function") throw new Error("expected a label formatter")
      return format({ value })
    }
    expect(yAxesOf(option)[0].name).toBe("GW")
    expect(text(a, 5000)).toBe("5")
    expect(text(b, 800)).toBe("0.8")
  })

  it("decides lone from the whole table, so no panel labels when siblings hold more series", () => {
    const payload = table(
      [
        ["network-a", "gas", "x", 5000],
        ["network-a", "gas", "y", 800],
        ["network-b", "gas", "x", 800],
      ],
      {
        columns: ["network", "carrier", "kind", "value"],
        encoding: { facet: "network", series: "kind", time: false, x: "carrier" },
      },
    )
    const { option } = compileChart(payload, compileOptions(payload, false))
    for (const item of seriesOf(option)) expect(labelOf(item)).toBeUndefined()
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
