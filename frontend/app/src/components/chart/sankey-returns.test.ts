import { describe, expect, it, vi } from "vitest"
import type { ECharts } from "echarts"
import { bindFigure, type FigureStyle } from "./figure-spec"
import { arcOpacities, overlaySankeyReturns, returnArcs, tinted, type NodeLayout, type ReturnStyle } from "./sankey-returns"

const box = { x: 20, y: 10, width: 400, height: 200 }
// a -> b -> c laid out left to right, the loop c -> a cut into a return
const nodes = new Map<string, NodeLayout>([
  ["a", { x: 0, y: 0, dx: 12, dy: 100, value: 10 }],
  ["b", { x: 200, y: 0, dx: 12, dy: 100, value: 10 }],
  ["c", { x: 388, y: 0, dx: 12, dy: 80, value: 8 }],
])
const style: ReturnStyle = { ink: "#1f2a36", surface: "#ffffff", fontFamily: "Plex", fontSize: 11, blur: 0.1 }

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
    expect(arc).toMatchObject({ source: "c", target: "a" })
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

  it("measures how far the U-turns reach past the box's sides", () => {
    // a 20 px pipe turning on 28 px control points: crown at 21 px, plus half the pipe and the casing
    const { reach } = returnArcs(nodes, box, [{ source: "c", target: "a", value: 2 }], style)
    expect(reach).toEqual({ left: 31.86, right: 31.86 })
    // a 40 px pipe turns on its own width: 30 + 20 + 0.86
    expect(returnArcs(nodes, box, [{ source: "c", target: "a", value: 4 }], style).reach.right).toBe(50.86)
    // a source short of the box's right edge reaches less
    const inset = new Map(nodes)
    inset.set("c", { x: 360, y: 0, dx: 12, dy: 80, value: 8 })
    expect(returnArcs(inset, box, [{ source: "c", target: "a", value: 2 }], style).reach.right).toBe(3.86)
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
    expect(arcs[1].label).toBe("")
    expect(depth).toBe(8 + 40 + 8 + 10 + 8)
  })

  it("is empty without returns", () => {
    expect(returnArcs(nodes, box, [], style)).toEqual({ arcs: [], depth: 0, reach: { left: 0, right: 0 } })
  })

  it("tints a colour towards the page ground and passes an unparseable one through", () => {
    expect(tinted("#000000", "#ffffff")).toBe("#737373")
    expect(tinted("#ffffff", "#000000")).toBe("#8c8c8c")
    expect(tinted("k", "#ffffff")).toBe("k")
  })
})

describe("arcOpacities", () => {
  const arcs = [
    { source: "c", target: "a" },
    { source: "b", target: "a" },
    { source: "c", target: "b" },
  ]

  it("keeps the arcs leaving or entering a hovered node and fades the rest", () => {
    expect(arcOpacities(arcs, { kind: "node", name: "b" }, 0.1)).toEqual([0.1, 1, 1])
    expect(arcOpacities(arcs, { kind: "node", name: "a" }, 0.1)).toEqual([1, 1, 0.1])
    expect(arcOpacities(arcs, { kind: "node", name: "ghost" }, 0.1)).toEqual([0.1, 0.1, 0.1])
  })

  it("fades every arc over a link, since the hovered link is never an arc", () => {
    expect(arcOpacities(arcs, { kind: "link" }, 0.1)).toEqual([0.1, 0.1, 0.1])
  })

  it("keeps every arc with nothing hovered, fading to ECharts' tenth by default", () => {
    expect(arcOpacities(arcs, null, 0.1)).toEqual([1, 1, 1])
    expect(arcOpacities(arcs, { kind: "link" })).toEqual([0.1, 0.1, 0.1])
  })
})

describe("overlaySankeyReturns", () => {
  it("does nothing on a chart without a sankey that carries returns", () => {
    const setOption = vi.fn()
    const chart = {
      setOption,
      getHeight: () => 300,
      getWidth: () => 600,
      getModel: () => ({ getSeriesCount: () => 1, getSeriesByIndex: () => ({ subType: "bar", option: {} }) }),
    } as unknown as ECharts
    overlaySankeyReturns(chart)
    expect(setOption).not.toHaveBeenCalled()
  })

  type Drawn = { id: string; style: { opacity?: number } }
  type Handler = (event: unknown) => void

  /**
   * A chart with one sankey carrying `returns`. Its zrender storage holds the
   * elements of the last graphic option set, so a hover's opacity changes land
   * on them; `on` records the handlers the overlay binds.
   */
  function sankeyChart(returns: unknown[], size: { width: number; height: number }, calls: unknown[], boxX = box.x) {
    const data = {
      count: () => nodes.size,
      getName: (i: number) => [...nodes.keys()][i],
      getItemLayout: (i: number) => [...nodes.values()][i],
    }
    const series = {
      seriesIndex: 0,
      subType: "sankey",
      layoutInfo: { ...box, x: boxX },
      option: { returns, returnStyle: style, left: boxX, right: 28, bottom: 28 },
      getData: () => data,
    }
    const handlers = new Map<string, Handler>()
    const bound: string[] = []
    let drawn: Drawn[] = []
    const chart = {
      setOption: (option: unknown) => {
        calls.push(option)
        const graphic = (option as { graphic?: Array<{ children: Array<{ id: string; style: Record<string, unknown> }> }> }).graphic
        if (graphic) {
          drawn = graphic[0].children.map((child) => {
            const element: Drawn & { setStyle: (key: string, value: number) => void } = {
              id: child.id,
              style: { opacity: child.style.opacity as number },
              setStyle(key, value) {
                this.style[key as "opacity"] = value
              },
            }
            return element
          })
        }
      },
      on: (name: string, _query: unknown, handler: Handler) => {
        bound.push(name)
        handlers.set(name, handler)
      },
      getZr: () => ({ storage: { traverse: (cb: (el: Drawn) => void) => drawn.forEach(cb) } }),
      getHeight: () => size.height,
      getWidth: () => size.width,
      getModel: () => ({ getSeriesCount: () => 1, getSeriesByIndex: () => series }),
    }
    return Object.assign(chart as unknown as ECharts, { handlers, bound, opacities: () => drawn.map((el) => el.style.opacity) })
  }

  it("draws casing, core, arrow and caption per arc, pushing the diagram up and in where the arcs need room", () => {
    const calls: unknown[] = []
    const returns = [{ source: "c", target: "a", value: 2, label: "C 2 GWh", lineStyle: { color: "#000000" } }]
    // 10 + 200 leaves 20 px, the lane needs 36: the diagram is pushed up by 16;
    // the box's 20 px left margin is short of the 31.86 the turn reaches, the 80 px on the right is not
    overlaySankeyReturns(sankeyChart(returns, { width: 500, height: 230 }, calls))
    expect(calls).toHaveLength(2)
    expect(calls[0]).toEqual({ series: [{ seriesIndex: 0, bottom: 44, left: 31.86 }] })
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
    expect(graphic[0].children[7].style).toMatchObject({ text: "C 2 GWh", fill: "#1f2a36", stroke: "#ffffff", lineWidth: 3, fontFamily: "Plex" })
    expect(graphic[0].children[7].style).not.toHaveProperty("backgroundColor")
  })

  it("pushes the right margin when a wide turn would leave the canvas", () => {
    const calls: unknown[] = []
    // a 40 px pipe reaches 50.86 past c's face, which sits on the box's right edge 28 px from the canvas edge
    overlaySankeyReturns(sankeyChart([{ source: "c", target: "a", value: 4 }], { width: 448, height: 400 }, calls))
    expect(calls[0]).toEqual({ series: [{ seriesIndex: 0, right: 50.86, left: 50.86 }] })
  })

  it("keeps a stacked panel's arcs above the next panel, not just above the canvas bottom", () => {
    const calls: unknown[] = []
    const data = {
      count: () => nodes.size,
      getName: (i: number) => [...nodes.keys()][i],
      getItemLayout: (i: number) => [...nodes.values()][i],
    }
    const returns = [{ source: "c", target: "a", value: 2 }]
    // the upper panel's floor is at 240: 10 + 200 leaves 30 px, the lane needs 36
    const upper = {
      seriesIndex: 0,
      subType: "sankey",
      layoutInfo: { ...box, x: 60 },
      option: { returns, returnStyle: style, left: 60, bottom: 28, panelBottom: 240 },
      getData: () => data,
    }
    const lower = {
      seriesIndex: 1,
      subType: "sankey",
      layoutInfo: { ...box, x: 60, y: 300 },
      option: { returns, returnStyle: style, left: 60, bottom: 28, panelBottom: 540 },
      getData: () => data,
    }
    const chart = {
      setOption: (option: unknown) => calls.push(option),
      on: () => undefined,
      getHeight: () => 540,
      getWidth: () => 600,
      getModel: () => ({ getSeriesCount: () => 2, getSeriesByIndex: (i: number) => [upper, lower][i] }),
    } as unknown as ECharts
    overlaySankeyReturns(chart)
    // only the upper panel is short of room; the lower one has 40 px to its floor
    expect(calls[0]).toEqual({ series: [{ seriesIndex: 0, bottom: 34 }] })
  })

  it("leaves the margins alone when the arcs fit", () => {
    const calls: unknown[] = []
    // a 10 px pipe reaches 26.86 past a's face; the box sits 60 px in
    overlaySankeyReturns(sankeyChart([{ source: "b", target: "a", value: 1 }], { width: 600, height: 400 }, calls, 60))
    expect(calls).toHaveLength(1)
    expect(calls[0]).toHaveProperty("graphic")
  })

  it("fades the arcs with the sankey's hover focus and brings them back on mouseout", () => {
    const calls: unknown[] = []
    const returns = [
      { source: "c", target: "a", value: 2 },
      { source: "b", target: "a", value: 1 },
    ]
    const chart = sankeyChart(returns, { width: 600, height: 400 }, calls, 60)
    overlaySankeyReturns(chart)
    expect([...chart.handlers.keys()]).toEqual(["mouseover", "mouseout"])
    // two arcs of three segments, cased and cored, with an arrow each and no caption
    expect(chart.opacities()).toEqual(Array<number>(14).fill(1))
    // over b: the c -> a arc fades, b -> a stays
    chart.handlers.get("mouseover")!({ seriesIndex: 0, dataType: "node", name: "b" })
    expect(chart.opacities()).toEqual([...Array<number>(7).fill(0.1), ...Array<number>(7).fill(1)])
    // over a link: both fade
    chart.handlers.get("mouseover")!({ seriesIndex: 0, dataType: "edge", name: "" })
    expect(chart.opacities()).toEqual(Array<number>(14).fill(0.1))
    // a redraw mid-hover (a resize) keeps the fade
    overlaySankeyReturns(chart)
    expect(chart.opacities()).toEqual(Array<number>(14).fill(0.1))
    chart.handlers.get("mouseout")!({})
    expect(chart.opacities()).toEqual(Array<number>(14).fill(1))
  })

  it("binds its hover handlers once per chart", () => {
    const chart = sankeyChart([{ source: "b", target: "a", value: 1 }], { width: 600, height: 400 }, [], 60)
    overlaySankeyReturns(chart)
    overlaySankeyReturns(chart)
    expect(chart.bound).toEqual(["mouseover", "mouseout"])
  })
})

describe("bindFigure", () => {
  it("colours a sankey's return arcs by their carrier and captions them with the amount alone", () => {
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
    expect(out.series[0].returns[0].label).toBe("1.5 GWh")
    expect(out.series[0].label.formatter({ name: "b", value: 1500 })).toBe("Fuel cell\n{amount|1.5 GWh}")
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
