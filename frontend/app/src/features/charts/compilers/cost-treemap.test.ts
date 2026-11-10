import { describe, expect, it } from "vitest"
import type { ChartRenderResponse } from "@/lib/api/types"
import { carrierColor } from "@/lib/registry/carriers"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { inkOn, mix } from "@/lib/registry/colour"
import { compileChart } from "./index"
import { compileOptions, fixture, seriesOf, titlesOf } from "./test-fixtures"

function withRevenue(): ChartRenderResponse {
  const payload = fixture("cost_treemap.cost_treemap")
  if (payload.data.kind !== "tree") throw new Error("expected a tree")
  const root = payload.data.root
  const group = root.children?.[0]
  if (!group) throw new Error("expected a group")
  const revenue = {
    ...group,
    name: "H2",
    children: [{ name: "electrolysis", dimension: "carrier", value: -250, children: [] }],
  }
  return { ...payload, data: { ...payload.data, root: { ...root, children: [group, revenue] } } }
}

describe("compileCostTreemap", () => {
  it("draws positive leaves in one System cost panel, coloured and inked per leaf", () => {
    const payload = fixture("cost_treemap.cost_treemap")
    const { option, height } = compileChart(payload, compileOptions(payload, false))
    const series = seriesOf(option)
    expect(series).toHaveLength(1)
    const [panel] = series
    if (panel.type !== "treemap") throw new Error("expected a treemap series")
    expect(panel.name).toBe("System cost")
    expect(panel.data).toHaveLength(1)
    const group = panel.data?.[0]
    expect(group?.name).toBe("AC")
    expect(group?.itemStyle?.color).toBe(
      mix(carrierColor("AC", payload.carriers ?? {}, false), chartTheme(false).surface, 0.8),
    )
    expect(panel.levels?.[0].itemStyle).toMatchObject({ borderRadius: 5 })
    expect(panel.levels?.[1].itemStyle).toMatchObject({ borderRadius: 5 })
    expect(panel.levels?.[2].itemStyle).toMatchObject({ borderRadius: 3 })
    expect(panel.label).toMatchObject({ position: "insideTopLeft", fontWeight: 500 })
    expect(panel.label?.rich).toMatchObject({
      amount: { fontSize: 9.5 },
      share: { fontSize: 8.5 },
    })
    const leaf = group?.children?.[0]
    expect(leaf?.name).toBe("gas")
    expect(leaf?.value).toBeGreaterThan(0)
    const fill = carrierColor("gas", payload.carriers ?? {}, false)
    expect(leaf?.itemStyle?.color).toBe(fill)
    expect(leaf?.label?.color).toBe(inkOn(fill, "#0b0b0b", "#ffffff"))
    const surface = chartTheme(false).surface
    expect(panel.itemStyle).toMatchObject({ color: surface, borderColor: surface })
    expect(panel.levels?.[0].itemStyle).toMatchObject({
      gapWidth: 3,
      borderWidth: 0,
      color: surface,
      borderColor: surface,
    })
    expect(panel.upperLabel?.color).toBe(chartTheme(false).ink)
    expect(panel.breadcrumb?.show).toBe(false)
    expect(height).toBe(340 + 3 * 4)
    expect(option.title).toBeUndefined()
  })

  it("adds a Revenues panel below when negative leaves exist, by magnitude", () => {
    const payload = withRevenue()
    const { option, height } = compileChart(payload, compileOptions(payload, true))
    const series = seriesOf(option)
    expect(series.map((s) => s.name)).toEqual(["System cost", "Revenues"])
    expect(titlesOf(option).map((t) => t.text)).toEqual(["System cost", "Revenues"])
    const [, revenues] = series
    if (revenues.type !== "treemap") throw new Error("expected a treemap series")
    expect(revenues.data?.[0].children?.[0].value).toBe(250)
    expect(typeof revenues.top).toBe("number")
    expect(typeof revenues.height).toBe("number")
    expect(height).toBe(340 + 3 * 4 + 200 + 2 * 28 + 16 + 12)
  })

  it("fits both panels into a given height", () => {
    const payload = withRevenue()
    const { option, height } = compileChart(
      payload,
      compileOptions(payload, false, { height: 400 }),
    )
    expect(height).toBe(400)
    const [costs, revenues] = seriesOf(option)
    if (costs.type !== "treemap" || revenues.type !== "treemap")
      throw new Error("expected treemap series")
    const bottom = Number(revenues.top) + Number(revenues.height)
    expect(bottom).toBeLessThanOrEqual(400 - 12 + 1)
    expect(Number(costs.top) + Number(costs.height)).toBeLessThanOrEqual(Number(revenues.top))
  })
})
