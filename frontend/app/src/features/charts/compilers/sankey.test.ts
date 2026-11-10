import { describe, expect, it } from "vitest"
import { carrierColor, carrierName } from "@/lib/registry/carriers"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { formatQuantity } from "./format"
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
      nodeWidth: 12,
      nodeGap: 12,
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
    const theme = chartTheme(false)
    expect(series.data?.[0].itemStyle).toMatchObject({
      borderColor: theme.ink,
      borderWidth: 1.15,
      borderRadius: 2,
    })
    expect(series.lineStyle).toMatchObject({ opacity: 0.55, curveness: 0.5 })
    expect(series.label).toMatchObject({
      textBorderColor: theme.surface,
      textBorderWidth: 2.5,
      rich: { amount: { fontSize: 9.5, color: theme.muted } },
    })
    expect(series.labelLayout).toEqual({ hideOverlap: true })
    expect(series.emphasis?.label).toMatchObject({
      backgroundColor: theme.surface,
      borderColor: theme.ink,
      padding: [2, 5],
    })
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
    expect(label("wind")).toBe(`${carrierName("wind", payload.carriers ?? {})} {amount|0}`)
    expect(label("battery net charge")).toBe(
      `${carrierName("battery", payload.carriers ?? {})} net charge {amount|0}`,
    )
  })

  it("clips a long name so the amount still shows", () => {
    const { option } = compileChart(payload, compileOptions(payload, false))
    const [series] = seriesOf(option)
    if (series.type !== "sankey") throw new Error("expected a sankey series")
    const formatter = series.label?.formatter
    if (typeof formatter !== "function") throw new Error("expected a label formatter")
    const text = formatter({
      name: "a very long node name that runs past the slot",
      componentType: "series",
      componentSubType: "sankey",
      componentIndex: 0,
      dataIndex: 0,
      data: {},
      value: 5,
      $vars: [],
    })
    expect(text).toMatch(/^.{27}… \{amount\|.+\}$/)
    expect(series.label?.overflow).toBeUndefined()
  })

  it("writes the amount as a compact quantity", () => {
    const { option } = compileChart(payload, compileOptions(payload, false))
    const [series] = seriesOf(option)
    if (series.type !== "sankey") throw new Error("expected a sankey series")
    const formatter = series.label?.formatter
    if (typeof formatter !== "function") throw new Error("expected a label formatter")
    const text = formatter({
      name: "wind",
      componentType: "series",
      componentSubType: "sankey",
      componentIndex: 0,
      dataIndex: 0,
      data: {},
      value: 1234567,
      $vars: [],
    })
    const amount = /\{amount\|([^}]*)\}/.exec(String(text))?.[1] ?? ""
    expect(amount).toBe(formatQuantity(1234567, payload.unit))
    expect(amount.length).toBeLessThan(12)
  })
})
