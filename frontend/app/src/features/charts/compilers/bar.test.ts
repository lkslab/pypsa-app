import { describe, expect, it } from "vitest"
import type { EChartsOption, ScatterSeriesOption } from "echarts"
import type { ChartRenderResponse } from "@/lib/api/types"
import { carrierColor } from "@/lib/registry/carriers"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { compileBar } from "./bar"
import { houseViolations } from "../gallery/invariants"
import { BASE, stackedPayload } from "./compare-fixtures"
import { compileChart } from "./index"
import { groundStrip } from "./theme"
import {
  compileOptions,
  fixture,
  gridsOf,
  legendLabels,
  legendOf,
  objectItems,
  one,
  seriesOf,
  tableFixture,
} from "./test-fixtures"
import type { TablePayload } from "./types"

/** `statistics.bar` over the scigrid carriers: enough categories to flip the chart horizontal. */
function scigridSized(): ChartRenderResponse {
  const base = fixture("statistics.bar")
  if (base.data.kind !== "table") throw new Error("statistics.bar is a table")
  const scigrid = fixture("capacity_map.capacity_map.scigrid")
  if (scigrid.data.kind !== "geo") throw new Error("the scigrid fixture is a map")
  const carriers = [
    ...new Set(scigrid.data.pies.flatMap((pie) => pie.slices.map((slice) => slice.carrier))),
  ]
  const rows = carriers.map((carrier, i) => [carrier, (i % 3) * 100 - 50])
  return { ...base, data: { ...base.data, rows } }
}

describe("compileBar", () => {
  it("scales the value axis once from its largest value and leaves per-unit money alone", () => {
    const base = tableFixture("statistics.bar")
    const axisOf = (unit: string, rows: (string | number)[][]) => {
      const payload = { ...base, unit, data: { ...base.data, rows } }
      const { option } = compileChart(payload, compileOptions(payload, false))
      const y = one(option.yAxis, "yAxis")
      const format = y.axisLabel?.formatter as ((value: number) => string) | undefined
      if (typeof format !== "function") throw new Error("expected a tick formatter")
      return { name: y.name, ticks: [500, 1500].map((value) => format(value)) }
    }
    expect(
      axisOf("MWh", [
        ["a", 1500],
        ["b", 200],
      ]),
    ).toEqual({ name: "GWh", ticks: ["0.5", "1.5"] })
    expect(axisOf("EUR / MWh", [["a", 1500]])).toEqual({
      name: "EUR / MWh",
      ticks: ["500", "1,500"],
    })
  })

  it("stays vertical on ac_dc_meshed and colours each bar by its carrier", () => {
    const payload = fixture("statistics.bar")
    const { option, height } = compileChart(payload, compileOptions(payload, false))
    const x = one(option.xAxis, "xAxis")
    const y = one(option.yAxis, "yAxis")
    expect(x.type).toBe("category")
    expect(y.type).toBe("value")
    expect(y.name).toBe("GW")
    expect(height).toBe(360)
    const [series] = seriesOf(option)
    if (series.type !== "bar") throw new Error("expected a bar series")
    expect(series.colorBy).toBe("data")
    const items = objectItems(series.data)
    expect(items.map((item) => item.name)).toEqual(["gas", "wind", "AC", "DC"])
    expect(items[0].itemStyle?.color).toBe(carrierColor("gas", payload.carriers ?? {}, false))
    expect(option.legend).toBeUndefined()
  })

  it("flips horizontal on the scigrid-sized category list, biggest first, and grows with the categories", () => {
    const payload = scigridSized()
    const { option, height } = compileChart(payload, compileOptions(payload, true))
    const x = one(option.xAxis, "xAxis")
    const y = one(option.yAxis, "yAxis")
    expect(x.type).toBe("value")
    expect(y.type).toBe("category")
    expect(y.inverse).toBe(true)
    const categories = y.type === "category" ? y.data : []
    expect(categories?.length).toBeGreaterThan(6)
    const [series] = seriesOf(option)
    if (series.type !== "bar") throw new Error("expected a bar series")
    const values = objectItems(series.data).map((item) =>
      typeof item.value === "number" ? Math.abs(item.value) : 0,
    )
    expect(values).toEqual([...values].sort((a, b) => b - a))
    expect(height).toBe(80 + (categories?.length ?? 0) * (10 + 9))
  })

  it("names and colours network series in network order", () => {
    const payload = fixture("statistics.bar.multi_network")
    const { option } = compileChart(payload, compileOptions(payload, false))
    expect(legendLabels(legendOf(option))).toEqual(["Network A", "Network B"])
    const palette = chartTheme(false).categorical
    const colours = seriesOf(option).map((series) =>
      series.type === "bar" ? series.itemStyle?.color : undefined,
    )
    expect(colours).toEqual([palette[0], palette[1]])
    expect(seriesOf(option).map((series) => series.name)).toEqual(["network-a", "network-b"])
  })

  it("stacks samesign when stacked", () => {
    const payload = tableFixture("statistics.stacked_bar")
    const { option } = compileBar(payload, compileOptions(payload, false))
    for (const series of seriesOf(option)) {
      if (series.type !== "bar") throw new Error("expected a bar series")
      expect(series.stack).toBe("total")
      expect(series.stackStrategy).toBe("samesign")
    }
    const plain = tableFixture("statistics.bar")
    expect(seriesOf(compileBar(plain, compileOptions(plain, false)).option)[0]).not.toHaveProperty(
      "stack",
    )
  })

  it("gives unstacked bars an ink border at 1.5 with radius 2 and stacked segments a surface seam", () => {
    const theme = chartTheme(false)
    const plain = tableFixture("statistics.bar")
    const [bar] = seriesOf(compileBar(plain, compileOptions(plain, false)).option)
    if (bar.type !== "bar") throw new Error("expected a bar series")
    expect(bar.itemStyle).toMatchObject({
      borderColor: theme.ink,
      borderWidth: 1.5,
      borderRadius: 2,
    })
    const stacked = tableFixture("statistics.stacked_bar")
    for (const series of seriesOf(compileBar(stacked, compileOptions(stacked, false)).option)) {
      if (series.type !== "bar") throw new Error("expected a bar series")
      expect(series.itemStyle).toMatchObject({
        borderColor: theme.surface,
        borderWidth: 0.86,
        borderRadius: 0,
      })
    }
  })

  it("draws the ground strip on the first series only and hides the category spine", () => {
    const multi = tableFixture("statistics.bar.multi_network")
    const payload = {
      ...tableFixture("statistics.stacked_bar"),
      data: multi.data,
    }
    const { option } = compileBar(payload, compileOptions(payload, false))
    const all = seriesOf(option)
    expect(all.length).toBeGreaterThan(1)
    all.forEach((series, i) => {
      if (series.type !== "bar") throw new Error("expected a bar series")
      if (i === 0) expect(series.markLine).toEqual(groundStrip(chartTheme(false), false))
      else expect(series.markLine).toBeUndefined()
    })
    const axis = one(option.xAxis, "xAxis")
    expect(axis.type).toBe("category")
    expect(axis.axisLine).toEqual({ show: false })
  })

  it("labels a lone unstacked series past the bar end, inside the end for negatives", () => {
    const base = tableFixture("statistics.bar")
    const rows = [
      ["a", 1500],
      ["b", -500],
    ]
    const payload = { ...base, unit: "MWh", data: { ...base.data, rows } }
    const { option } = compileBar(payload, compileOptions(payload, false))
    const [series] = seriesOf(option)
    if (series.type !== "bar") throw new Error("expected a bar series")
    const theme = chartTheme(false)
    expect(series.labelLayout).toEqual({ hideOverlap: true })
    expect(series.label).toMatchObject({
      show: true,
      position: "top",
      fontSize: 9.5,
      color: theme.muted,
    })
    const format = series.label?.formatter
    if (typeof format !== "function") throw new Error("expected a label formatter")
    expect(format({ value: 1500 } as never)).toBe("1.5")
    const negative = objectItems(series.data).find((item) => item.name === "b")
    expect(negative?.label).toMatchObject({ position: "insideBottom" })
    // Stacked bars and several series carry no label.
    const stacked = tableFixture("statistics.stacked_bar")
    for (const item of seriesOf(compileBar(stacked, compileOptions(stacked, false)).option)) {
      if (item.type !== "bar") throw new Error("expected a bar series")
      expect(item.label).toBeUndefined()
    }
  })

  it("anchors a negative horizontal bar's label at its far end", () => {
    const base = tableFixture("statistics.bar")
    const rows = Array.from({ length: 12 }, (_, i) => [
      `category number ${i}`,
      i === 0 ? -900 : 100,
    ])
    const payload = { ...base, unit: "MWh", data: { ...base.data, rows } }
    const { option } = compileBar(payload, compileOptions(payload, false))
    const [series] = seriesOf(option)
    if (series.type !== "bar") throw new Error("expected a bar series")
    expect(series.label).toMatchObject({ position: "right" })
    const negative = objectItems(series.data).find((item) => item.name === "category number 0")
    expect(negative?.label).toMatchObject({ position: "insideLeft" })
  })

  it("draws a single series over a non-carrier x dimension in one colour", () => {
    const payload = fixture("attribute.bar")
    const { option } = compileChart(payload, compileOptions(payload, false))
    const [series] = seriesOf(option)
    if (series.type !== "bar") throw new Error("expected a bar series")
    expect(series.colorBy).toBeUndefined()
    expect(series.itemStyle?.color).toBe(chartTheme(false).categorical[0])
    expect(objectItems(series.data)).toEqual([])
  })

  it("tilts the category labels when four bars share a narrow plot", () => {
    const payload = fixture("statistics.bar")
    const narrow = one(
      compileChart(payload, compileOptions(payload, false, { width: 340 })).option.xAxis,
      "xAxis",
    )
    expect(narrow.axisLabel).toMatchObject({ rotate: 30, hideOverlap: true })
    const wide = one(
      compileChart(payload, compileOptions(payload, false, { width: 900 })).option.xAxis,
      "xAxis",
    )
    expect(wide.axisLabel?.rotate).toBeUndefined()
  })

  it("keeps room below a bottom legend and above a vertical axis for the unit", () => {
    const payload = fixture("statistics.bar.multi_network")
    const { option, height } = compileChart(payload, compileOptions(payload, false))
    const [grid] = gridsOf(option)
    expect(grid.top).toBe(36)
    expect(grid.bottom).toBe(8 + 21)
    expect(height).toBe(360 + 21)
  })

  it("widens the value axis to a reference value above the bars, stacked or not", () => {
    const base = tableFixture("statistics.bar")
    const payload: TablePayload = {
      ...base,
      data: {
        ...base.data,
        rows: [
          ["a", 300],
          ["b", 200],
        ],
        encoding: {
          ...base.data.encoding,
          reference_lines: [{ value: 500, axis: "primary", orientation: "horizontal" }],
        },
      },
    }
    for (const totals of [undefined, { net: false, share: false }]) {
      const { option } = compileBar(payload, compileOptions(payload, false), totals)
      expect(Number(one(option.yAxis, "yAxis").max)).toBeGreaterThanOrEqual(500)
    }
  })
})

describe("compileBar with totals", () => {
  const compile = (
    payload: TablePayload,
    totals: { net: boolean; share: boolean },
    isDark = false,
  ) => compileBar(payload, compileOptions(payload, isDark), totals)
  const markerOf = (option: EChartsOption) =>
    seriesOf(option).find((s): s is ScatterSeriesOption => s.type === "scatter" && s.name === "Net")
  const pointsOf = (option: EChartsOption) => {
    const data = markerOf(option)?.data
    return Array.isArray(data)
      ? objectItems<{ name?: unknown; symbol?: unknown; value?: unknown }>(data)
      : []
  }

  it("stacks same-sign and puts a diamond where a value is negative, a hidden point elsewhere", () => {
    const payload = stackedPayload()
    const { option } = compile(payload, { net: true, share: false })
    const bars = seriesOf(option).filter((s) => s.type === "bar")
    expect(bars.length).toBe(2)
    for (const bar of bars) {
      expect(bar).toMatchObject({ stack: "total", stackStrategy: "samesign" })
    }
    const points = pointsOf(option)
    expect(points.map((p) => [p.name, p.symbol])).toEqual([
      [BASE, "circle"],
      ["m-50", "diamond"],
      ["m-150", "circle"],
    ])
    expect(points[0]).toMatchObject({ itemStyle: { color: "transparent" } })
    expect(points[0]).not.toMatchObject({ itemStyle: { opacity: 0 } })
    expect(points.map((p) => p.value)).toEqual([
      [BASE, 100],
      ["m-50", 60],
      ["m-150", 120],
    ])
  })

  it("keeps the lettered total visible for the gallery stack, one label per member", () => {
    const payload = tableFixture("compare.stacked")
    const { option } = compile(payload, { net: true, share: false })
    const marker = markerOf(option)
    expect(marker?.label?.show).toBe(true)
    const points = pointsOf(option)
    expect(points).toHaveLength(4)
    // Zero opacity would blank the label with the point.
    points.forEach((p) => expect(p).not.toMatchObject({ itemStyle: { opacity: 0 } }))
  })

  it("moves a diamond's label clear of the bar", () => {
    const { option } = compile(stackedPayload(), { net: true, share: false })
    const [, diamond] = pointsOf(option) as { label?: { position?: string; distance?: number } }[]
    expect(diamond.label?.position).toBe("right")
    expect(diamond.label?.distance).toBeGreaterThanOrEqual(20)
    const [hidden] = pointsOf(option) as { label?: unknown }[]
    expect(hidden.label).toBeUndefined()
  })

  it("letters the totals for ten members or fewer", () => {
    const rows = Array.from({ length: 11 }, (_, i) => [`m${i}`, "Power", 10 + i])
    const few = compile(stackedPayload(rows.slice(0, 10)), {
      net: true,
      share: false,
    }).option
    const many = compile(stackedPayload(rows), {
      net: true,
      share: false,
    }).option
    expect(markerOf(few)?.label?.show).toBe(true)
    expect(markerOf(many)?.label?.show).toBe(false)
  })

  it("draws no marker for balances or shares, and caps shares at 100", () => {
    const payload = stackedPayload()
    expect(markerOf(compile(payload, { net: false, share: false }).option)).toBeUndefined()
    const share = compile(payload, { net: true, share: true }).option
    expect(markerOf(share)).toBeUndefined()
    expect(one(share.yAxis, "yAxis")).toMatchObject({ max: 100 })
  })

  it("appends the change against the reference to the tooltip", () => {
    const payload = stackedPayload()
    const { option } = compile(payload, { net: true, share: false })
    const tip = one(option.tooltip, "tooltip").formatter as (p: unknown) => string
    const point = {
      seriesName: "Power",
      name: "m-150",
      seriesIndex: 0,
      value: 90,
      marker: "",
    }
    const html = tip([point])
    expect(html).toContain("vs Base")
    expect(html).toContain("+<b>30</b>")
    expect(html).toContain("(+50.0%)")
    expect(tip([{ ...point, name: BASE, value: 60 }])).not.toContain("vs Base")
  })

  it.each([false, true])("keeps the house style (dark: %s)", (isDark) => {
    const payload = stackedPayload()
    const { option } = compile(payload, { net: true, share: false }, isDark)
    expect(houseViolations(option, chartTheme(isDark))).toEqual([])
  })
})
