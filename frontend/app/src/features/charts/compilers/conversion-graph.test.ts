import { describe, expect, it } from "vitest"
import { carrierColor } from "@/lib/registry/carriers"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { mix } from "@/lib/registry/colour"
import { compileChart } from "./index"
import { compileOptions, fixture, objectItems, seriesOf } from "./test-fixtures"

describe("compileConversionGraph", () => {
  const recorded = fixture("conversion_graph.conversion_graph")
  if (recorded.data.kind !== "graph") throw new Error("expected a graph")
  const none: NonNullable<typeof recorded.data.sectors> = []
  // The recorded graph spans two sectors, and the plain fit is the one without ellipses.
  const payload = { ...recorded, data: { ...recorded.data, sectors: none } }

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

describe("compileConversionGraph overlay", () => {
  const recorded = fixture("conversion_graph.conversion_graph")
  if (recorded.data.kind !== "graph") throw new Error("expected a graph")
  const none: NonNullable<typeof recorded.data.sectors> = []
  const graph = { ...recorded.data, sectors: none }
  const base = { ...recorded, data: graph }
  const withData = (data: typeof graph) => ({ ...base, data })
  const sectors = [
    { name: "Power" as const, cx: 100, cy: 100, rx: 80, ry: 60 },
    { name: "Heat" as const, cx: 400, cy: 120, rx: 70, ry: 50 },
  ]
  const nodesOf = (compiled: ReturnType<typeof compileChart>) => {
    const [series] = seriesOf(compiled.option)
    if (series.type !== "graph") throw new Error("expected a graph series")
    return { series, nodes: objectItems(series.data) }
  }

  it("gives no hook and the graph id when there are no sectors and few nodes", () => {
    const compiled = compileChart(base, compileOptions(base, false))
    expect(compiled.afterRender).toBeUndefined()
    const { series, nodes } = nodesOf(compiled)
    expect(series.id).toBe("graph")
    expect([series.top, series.left, series.right, series.bottom]).toEqual([40, 40, 40, 40])
    expect(nodes.some((n) => n.label?.show !== undefined)).toBe(false)
  })

  it("fits over the ellipse extents and boxes the series to the node bounds", () => {
    const placed = {
      ...graph,
      nodes: graph.nodes.map((n, i) => ({ ...n, x: 100 + 40 * i, y: 100 + 10 * i })),
      sectors,
    }
    const p = withData(placed)
    const width = 720
    const compiled = compileChart(p, compileOptions(p, false, { width }))
    const { series, nodes } = nodesOf(compiled)
    expect(compiled.afterRender).toBeTypeOf("function")
    const xs = nodes.map((n) => n.x ?? 0)
    const ys = nodes.map((n) => n.y ?? 0)
    // The ellipses reach left of every node, so the nodes no longer touch the left edge.
    expect(Math.min(...xs)).toBeGreaterThan(48)
    expect(Math.min(...ys)).toBeGreaterThan(48)
    expect(series.left).toBeCloseTo(Math.min(...xs), 0)
    expect(series.top).toBeCloseTo(Math.min(...ys), 0)
    expect(series.right).toBeCloseTo(width - Math.max(...xs), 0)
    expect(series.bottom).toBeCloseTo((compiled.height ?? 0) - Math.max(...ys), 0)
  })

  it("hides component labels above 60 nodes and keeps bus labels", () => {
    const template = graph.nodes.find((n) => n.kind !== "bus")
    const bus = graph.nodes.find((n) => n.kind === "bus")
    if (!template || !bus) throw new Error("fixture lacks nodes")
    const many = Array.from({ length: 60 }, (_, i) => ({
      ...template,
      id: `c${i}`,
      name: `c${i}`,
      x: i,
      y: i % 7,
    }))
    const p = withData({ ...graph, nodes: [bus, ...many] })
    const compiled = compileChart(p, compileOptions(p, false))
    const { nodes } = nodesOf(compiled)
    expect(compiled.afterRender).toBeTypeOf("function")
    expect(nodes.find((n) => n.name === bus.name)?.label?.show).not.toBe(false)
    expect(nodes.filter((n) => n.name !== bus.name).every((n) => n.label?.show === false)).toBe(
      true,
    )
  })
})
