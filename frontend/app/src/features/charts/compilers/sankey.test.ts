import { describe, expect, it } from "vitest"
import { carrierColor, carrierName } from "@/lib/registry/carriers"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { compileChart } from "./index"
import { compileOptions, fixture, seriesOf } from "./test-fixtures"

describe("compileSankey", () => {
  const payload = fixture("sankey.sankey")

  it("colours nodes by their dimension and links by carrier, labelled by display name", () => {
    const { option, height } = compileChart(payload, compileOptions(payload, false))
    const [series] = seriesOf(option)
    if (series.type !== "sankey") throw new Error("expected a sankey series")
    expect(series).toMatchObject({
      nodeAlign: "justify",
      nodeWidth: 14,
      nodeGap: 10,
      draggable: false,
    })
    const records = payload.carriers ?? {}
    expect(series.data?.map((node) => node.itemStyle?.color)).toEqual([
      carrierColor("AC", records, false),
      carrierColor("battery", records, false),
      carrierColor("wind", records, false),
      carrierColor("unassigned", records, false),
    ])
    expect(series.links?.[0].lineStyle?.color).toBe(carrierColor("wind", records, false))
    if (payload.data.kind !== "sankey") throw new Error("expected a sankey")
    expect(series.links?.map((link) => link.value)).toEqual(
      payload.data.links.map((link) => link.value),
    )
    const formatter = series.label?.formatter
    expect(typeof formatter === "function").toBe(true)
    expect(series.label?.color).toBe(chartTheme(false).ink)
    expect(height).toBe(300)
    expect(series.data?.map((node) => node.name)).toEqual([
      "AC",
      "battery net charge",
      "wind",
      "unassigned",
    ])
  })

  it("names a node apart from its carrier by its own name, with the carrier's display name in it", () => {
    const { option } = compileChart(payload, compileOptions(payload, true))
    const [series] = seriesOf(option)
    if (series.type !== "sankey") throw new Error("expected a sankey series")
    const formatter = series.label?.formatter
    if (typeof formatter !== "function") throw new Error("expected a label formatter")
    const label = (name: string) =>
      formatter({
        name,
        componentType: "series",
        componentSubType: "sankey",
        componentIndex: 0,
        dataIndex: 0,
        data: {},
        value: 0,
        $vars: [],
      })
    expect(label("wind")).toBe(carrierName("wind", payload.carriers ?? {}))
    expect(label("battery net charge")).toBe(
      `${carrierName("battery", payload.carriers ?? {})} net charge`,
    )
  })
})
