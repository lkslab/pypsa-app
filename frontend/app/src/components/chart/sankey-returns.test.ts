import { describe, expect, it, vi } from "vitest"
import type { ECharts } from "echarts"
import { bindFigure, type FigureStyle } from "./figure-spec"
import { overlaySankeyReturns, returnArcs, tinted, type NodeLayout, type ReturnStyle } from "./sankey-returns"

const box = { x: 20, y: 10, width: 400, height: 200 }
// a -> b -> c laid out left to right, the loop c -> a cut into a return
const nodes = new Map<string, NodeLayout>([
  ["a", { x: 0, y: 0, dx: 12, dy: 100, value: 10 }],
  ["b", { x: 200, y: 0, dx: 12, dy: 100, value: 10 }],
  ["c", { x: 388, y: 0, dx: 12, dy: 80, value: 8 }],
])
const style: ReturnStyle = { ink: "#1f2a36", surface: "#ffffff", fontFamily: "Plex", fontSize: 11 }

describe("returnArcs", () => {
  it("draws a pipe of the flow's width from the source's right face down a lane and into the target", () => {
    const { arcs, depth } = returnArcs(
      nodes,
      box,
      [{ source: "c", target: "a", value: 2, label: "C 2 GWh", lineStyle: { color: "#000000" } }],
      style,
    )
    expect(arcs).toHaveLength(1)
    const [arc] = arcs
    // 2 of c's 8 units over its 80 px face: a 20 px pipe
    expect(arc.width).toBe(20)
    // black over white at the house tint
    expect(arc.color).toBe("#737373")
    expect(arc.label).toBe("C 2 GWh")
    const [out, lane, back] = arc.segments
    // leaves the bottom of c's right face (x = 20 + 388 + 12, y = 10 + 80 - 10) and turns down
    expect(out).toEqual({
      type: "bezierCurve",
      shape: { x1: 420, y1: 80, cpx1: 448, cpy1: 80, cpx2: 448, cpy2: 228, x2: 420, y2: 228 },
    })
    // runs along a lane under the box (y = 10 + 200 + 8 + 10) to a's left face, then up into it
    expect(lane).toEqual({ type: "line", shape: { x1: 420, y1: 228, x2: 20, y2: 228 } })
    expect(back).toMatchObject({ type: "bezierCurve", shape: { x1: 20, y1: 228, x2: 20, y2: 100 } })
    expect(arc.arrow).toEqual({ x: 220, y: 228 })
    // the lane needs 8 + 20 + 8 px below the box
    expect(depth).toBe(36)
  })

  it("stacks several returns in their own lanes and skips what it cannot place", () => {
    const { arcs, depth } = returnArcs(
      nodes,
      box,
      [
        { source: "c", target: "a", value: 4 },
        { source: "b", target: "a", value: 1 },
        { source: "ghost", target: "a", value: 1 },
        { source: "c", target: "b", value: 0 },
      ],
      style,
    )
    expect(arcs.map((a) => a.width)).toEqual([40, 10])
    expect(arcs.map((a) => a.arrow.y)).toEqual([238, 271])
    expect(arcs[1].label).toBe("b")
    expect(depth).toBe(8 + 40 + 8 + 10 + 8)
  })

  it("is empty without returns", () => {
    expect(returnArcs(nodes, box, [], style)).toEqual({ arcs: [], depth: 0 })
  })

  it("tints a colour towards the page ground and passes an unparseable one through", () => {
    expect(tinted("#000000", "#ffffff")).toBe("#737373")
    expect(tinted("#ffffff", "#000000")).toBe("#8c8c8c")
    expect(tinted("k", "#ffffff")).toBe("k")
  })
})

describe("overlaySankeyReturns", () => {
  it("does nothing on a chart without a sankey that carries returns", () => {
    const setOption = vi.fn()
    const chart = {
      setOption,
      getHeight: () => 300,
      getModel: () => ({ getSeriesCount: () => 1, getSeriesByIndex: () => ({ subType: "bar", option: {} }) }),
    } as unknown as ECharts
    overlaySankeyReturns(chart)
    expect(setOption).not.toHaveBeenCalled()
  })

  it("draws casing, core, arrow and caption per arc, pushing the diagram up when the lane needs room", () => {
    const calls: unknown[] = []
    const data = {
      count: () => nodes.size,
      getName: (i: number) => [...nodes.keys()][i],
      getItemLayout: (i: number) => [...nodes.values()][i],
    }
    const series = {
      seriesIndex: 0,
      subType: "sankey",
      layoutInfo: { ...box },
      option: {
        returns: [{ source: "c", target: "a", value: 2, label: "C 2 GWh", lineStyle: { color: "#000000" } }],
        returnStyle: style,
        bottom: 28,
      },
      getData: () => data,
    }
    const chart = {
      setOption: (option: unknown) => calls.push(option),
      // 10 + 200 leaves 20 px, the lane needs 36: the diagram is pushed up by 16
      getHeight: () => 230,
      getModel: () => ({ getSeriesCount: () => 1, getSeriesByIndex: () => series }),
    } as unknown as ECharts
    overlaySankeyReturns(chart)
    expect(calls).toHaveLength(2)
    expect(calls[0]).toEqual({ series: [{ seriesIndex: 0, bottom: 44 }] })
    const graphic = (
      calls[1] as { graphic: Array<{ id: string; children: Array<{ type: string; style: Record<string, unknown> }> }> }
    ).graphic
    expect(graphic[0].id).toBe("sankey-returns")
    expect(graphic[0].children.map((c) => c.type)).toEqual([
      "bezierCurve", "line", "bezierCurve",
      "bezierCurve", "line", "bezierCurve",
      "polygon", "text",
    ])
    expect(graphic[0].children[0].style).toMatchObject({ stroke: "#1f2a36", lineWidth: 20 + 2 * 0.86 })
    expect(graphic[0].children[3].style).toMatchObject({ stroke: "#737373", lineWidth: 20, fill: "none" })
    expect(graphic[0].children[7].style).toMatchObject({ text: "C 2 GWh", fill: "#1f2a36", fontFamily: "Plex" })
  })
})

describe("bindFigure", () => {
  it("colours a sankey's return arcs by their carrier and captions them with name and amount", () => {
    const style: FigureStyle = {
      colorFor: (name) => (name === "H2" ? "#123456" : undefined),
      nameFor: (n) => (n === "b" ? "Fuel cell" : n),
    }
    const out = bindFigure(
      {
        unit: "MWh",
        option: {
          series: [
            {
              type: "sankey",
              data: [{ name: "a", value: 1500 }, { name: "b", value: 1500 }],
              links: [{ source: "a", target: "b", value: 1500, colorKey: { dimension: "carrier", value: "H2" } }],
              returns: [{ source: "b", target: "a", value: 1500, colorKey: { dimension: "carrier", value: "H2" } }],
            },
          ],
        },
      },
      style,
    ).option as {
      series: Array<{
        returns: Array<{ lineStyle: { color: string }; label: string }>
        label: { formatter: (p: { name: string; value?: number }) => string }
      }>
    }
    expect(out.series[0].returns[0].lineStyle.color).toBe("#123456")
    expect(out.series[0].returns[0].label).toBe("Fuel cell 1.5 GWh")
    expect(out.series[0].label.formatter({ name: "b", value: 1500 })).toBe("Fuel cell 1.5 GWh")
    expect(out.series[0].label.formatter({ name: "a" })).toBe("a")
  })

  it("names a node renamed off its carrier with the carrier's display name and the same suffix", () => {
    const style: FigureStyle = {
      colorFor: () => undefined,
      nameFor: (n) => (n === "urban central heat" ? "District heat" : n),
    }
    const out = bindFigure(
      {
        option: {
          series: [
            {
              type: "sankey",
              data: [
                { name: "urban central heat", colorKey: { dimension: "bus_carrier", value: "urban central heat" } },
                { name: "urban central heat load", colorKey: { dimension: "carrier", value: "urban central heat" } },
              ],
              links: [{ source: "urban central heat", target: "urban central heat load", value: 1 }],
            },
          ],
        },
      },
      style,
    ).option as { series: Array<{ label: { formatter: (p: { name: string }) => string } }> }
    expect(out.series[0].label.formatter({ name: "urban central heat load" })).toBe("District heat load")
    expect(out.series[0].label.formatter({ name: "urban central heat" })).toBe("District heat")
  })
})
