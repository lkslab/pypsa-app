import { describe, expect, it } from "vitest"
import { carrierColor } from "@/lib/registry/carriers"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { mix } from "@/lib/registry/colour"
import { compileChart } from "./index"
import { compileOptions, fixture, objectItems, seriesOf } from "./test-fixtures"

describe("compileConversionGraph", () => {
  const payload = fixture("conversion_graph.conversion_graph")

  it("fits the layout to the canvas with one symbol per kind, edges by bus carrier", () => {
    const width = 640
    const { option, height } = compileChart(payload, compileOptions(payload, false, { width }))
    const [series] = seriesOf(option)
    if (series.type !== "graph") throw new Error("expected a graph series")
    expect(series.layout).toBe("none")
    expect(series.roam).toBe(true)
    const nodes = objectItems(series.data)
    expect(nodes).toHaveLength(9)
    for (const node of nodes) {
      expect(node.x).toBeGreaterThanOrEqual(48)
      expect(node.x).toBeLessThanOrEqual(width - 48)
      expect(node.y).toBeGreaterThanOrEqual(48)
      expect(node.y).toBeLessThanOrEqual(height - 48)
    }
    expect(Math.max(...nodes.map((n) => n.x ?? 0))).toBe(width - 48)
    expect(Math.max(...nodes.map((n) => n.y ?? 0))).toBe(height - 48)
    const bus = nodes.find((n) => n.name === "electricity-Carrier")
    expect(bus).toMatchObject({ symbol: "circle", symbolSize: 22 })
    expect(bus?.label).toMatchObject({ fontSize: 12, fontWeight: 500 })
    expect(bus?.itemStyle).toMatchObject({ borderColor: chartTheme(false).surface, borderWidth: 2 })
    const part = nodes.find((n) => n.symbol !== "circle")
    const hue = String(part?.itemStyle?.borderColor)
    expect(part?.itemStyle).toMatchObject({ borderWidth: 1.15 })
    expect(part?.itemStyle?.color).toBe(mix(hue, chartTheme(false).surface, 0.4))
    expect(series.lineStyle).toMatchObject({ opacity: 0.45, width: 1.5, curveness: 0.25 })
    expect(series.edgeSymbolSize).toBe(6)
    expect(series.emphasis?.lineStyle).toMatchObject({ width: 3 })
    expect(bus?.itemStyle?.color).toBe(
      carrierColor("electricity-Carrier", payload.carriers ?? {}, false),
    )
    if (payload.data.kind !== "graph") throw new Error("expected a graph")
    const kinds = new Map(payload.data.nodes.map((n) => [n.name, n.kind]))
    const symbol = { bus: "circle", link: "diamond", generator: "triangle", storage: "roundRect" }
    for (const node of nodes)
      expect(node.symbol).toBe(symbol[kinds.get(String(node.name)) ?? "bus"])
    const flipped = nodes.filter((n) => (n.x ?? 0) > 0.8 * width)
    expect(flipped.length).toBeGreaterThan(0)
    for (const node of flipped) expect(node.label?.position).toBe("left")
    expect(series.links?.[0].lineStyle?.color).toBe(
      carrierColor("electricity-Carrier", payload.carriers ?? {}, false),
    )
    expect(height).toBe(Math.round(400 + 3.2 * 9))
  })

  it("labels nodes by display name", () => {
    const { option } = compileChart(payload, compileOptions(payload, true))
    const [series] = seriesOf(option)
    if (series.type !== "graph") throw new Error("expected a graph series")
    const formatter = series.label?.formatter
    if (typeof formatter !== "function") throw new Error("expected a label formatter")
    expect(
      formatter({
        name: "electricity-Carrier",
        componentType: "series",
        componentSubType: "graph",
        componentIndex: 0,
        dataIndex: 0,
        data: {},
        value: 0,
        $vars: [],
      }),
    ).toBe("Electricity")
  })
})
