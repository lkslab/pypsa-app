import { describe, expect, it } from "vitest"
import type { ChartRenderResponse } from "@/lib/api/types"
import { carrierColor } from "@/lib/registry/carriers"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { compileBar } from "./bar"
import { compileChart } from "./index"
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
  it("stays vertical on ac_dc_meshed and colours each bar by its carrier", () => {
    const payload = fixture("statistics.bar")
    const { option, height } = compileChart(payload, compileOptions(payload, false))
    const x = one(option.xAxis, "xAxis")
    const y = one(option.yAxis, "yAxis")
    expect(x.type).toBe("category")
    expect(y.type).toBe("value")
    expect(y.name).toBe("MW")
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
    expect(grid.bottom).toBe(8 + 22)
    expect(height).toBe(360 + 22)
  })
})
