import * as echarts from "echarts"
import { describe, expect, it } from "vitest"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { chartPalette } from "../palette"
import { fixture } from "./test-fixtures"
import { pipePoints, returnLanes, SANKEY_RETURNS_ID, sankeyReturnsHook } from "./sankey-returns"

const box = { x: 40, y: 20, width: 600, height: 200 }
const boxes = new Map([
  ["a", { x: 0, y: 0, dx: 12, dy: 100, value: 100 }],
  ["b", { x: 300, y: 0, dx: 12, dy: 100, value: 100 }],
  ["d", { x: 60, y: 0, dx: 12, dy: 100, value: 100 }],
  ["c", { x: 588, y: 120, dx: 12, dy: 80, value: 40 }],
])

describe("returnLanes", () => {
  it("sizes a pipe by its node's scale, at least 2 px, and stacks lanes widest first", () => {
    const { lanes } = returnLanes(
      [
        { source: "c", target: "a", value: 20, carrier: "AC" },
        { source: "b", target: "a", value: 0.5, carrier: "wind" },
      ],
      boxes,
      box,
    )
    expect(lanes.map((l) => l.width)).toEqual([40, 2])
    // box bottom 220, 8 gap, then width + 8 deep per lane
    expect(lanes[0]!.y).toBe(220 + 8 + 20)
    expect(lanes[1]!.y).toBe(220 + 8 + 40 + 8 + 1)
  })

  it("leaves the bottom band of the source's right face and enters the target's left face", () => {
    const [lane] = returnLanes(
      [{ source: "b", target: "a", value: 10, carrier: "AC" }],
      boxes,
      box,
    ).lanes
    expect(lane).toMatchObject({
      width: 10,
      sx: 40 + 312,
      sy: 20 + 100 - 5,
      tx: 40,
      ty: 20 + 100 - 5,
    })
    expect(lane!.reach).toBe(28)
  })

  it("turns on the pipe's own width once wider than 28", () => {
    const [lane] = returnLanes(
      [{ source: "a", target: "b", value: 50, carrier: "AC" }],
      boxes,
      box,
    ).lanes
    expect(lane!.reach).toBe(50)
  })

  it("throws on a return whose nodes are not laid out", () => {
    expect(() =>
      returnLanes([{ source: "x", target: "a", value: 5, carrier: "AC" }], boxes, box),
    ).toThrow(/not laid out/)
  })

  it("needs the lanes' depth below the box and no side room while the turns stay inside it", () => {
    const { need } = returnLanes(
      [{ source: "b", target: "d", value: 10, carrier: "AC" }],
      boxes,
      box,
    )
    expect(need.bottom).toBe(8 + 10 + 8)
    expect(need.left).toBe(0)
    expect(need.right).toBe(0)
  })

  it("needs side room where a turn would reach past the box", () => {
    const { need } = returnLanes(
      [{ source: "c", target: "a", value: 20, carrier: "AC" }],
      boxes,
      box,
    )
    expect(need.right).toBeGreaterThan(0)
    expect(need.left).toBeGreaterThan(0)
  })
})

describe("pipePoints", () => {
  it("runs out, along the lane and back in", () => {
    const [lane] = returnLanes(
      [{ source: "b", target: "a", value: 10, carrier: "AC" }],
      boxes,
      box,
    ).lanes
    const points = pipePoints(lane!)
    expect(points[0]).toEqual([352, 115])
    expect(points.at(-1)).toEqual([40, 115])
    expect(points).toContainEqual([352, 233])
    expect(points).toContainEqual([40, 233])
  })
})

/** The sankey's series model, as the hook reads it. */
const marginsOf = (chart: echarts.ECharts) =>
  (
    chart as unknown as {
      getModel(): {
        getSeriesByIndex(i: number): { option: { bottom: number } }
      }
    }
  )
    .getModel()
    .getSeriesByIndex(0).option

describe("sankeyReturnsHook", () => {
  const payload = fixture("sankey.sankey")
  const palette = chartPalette(payload, false)
  const theme = chartTheme(false)

  function chartWith(
    returns: {
      source: string
      target: string
      value: number
      carrier: string
    }[],
    bottom = 20,
  ) {
    const chart = echarts.init(null, undefined, {
      renderer: "svg",
      ssr: true,
      width: 600,
      height: 300,
    })
    const option = {
      animation: false,
      series: [
        {
          type: "sankey",
          id: "sankey",
          left: 20,
          right: 20,
          top: 20,
          bottom,
          data: [
            { name: "a", value: 10 },
            { name: "b", value: 10 },
          ],
          links: [{ source: "a", target: "b", value: 10 }],
        },
      ],
    }
    chart.setOption(option)
    const hook = sankeyReturnsHook(returns, palette, theme, (v) => `${v} MW`)
    return { chart, hook, option }
  }

  it("leaves the margins alone when the lanes already fit", () => {
    const { chart, hook } = chartWith([{ source: "b", target: "a", value: 1, carrier: "AC" }], 120)
    hook(chart)
    const series = { option: marginsOf(chart) }
    expect(series.option.bottom).toBe(120)
    chart.dispose()
  })

  it("draws one group with the pipes, grows the bottom margin and removes it on dispose", () => {
    const { chart, hook } = chartWith([{ source: "b", target: "a", value: 4, carrier: "AC" }])
    const dispose = hook(chart)
    const svg = chart.renderToSVGString()
    expect(svg).toContain("4 MW")
    const graphic = (chart.getOption() as { graphic?: { elements?: { id?: string }[] }[] }).graphic
    expect(graphic?.[0]?.elements?.some((e) => String(e.id).startsWith(SANKEY_RETURNS_ID))).toBe(
      true,
    )
    const series = { option: marginsOf(chart) }
    expect(series.option.bottom).toBeGreaterThan(20)
    dispose()
    expect(chart.renderToSVGString()).not.toContain("4 MW")
    chart.dispose()
  })

  it("redraws after a resize and after a fresh option without throwing", () => {
    const { chart, hook, option } = chartWith([
      { source: "b", target: "a", value: 4, carrier: "AC" },
    ])
    let dispose = hook(chart)
    // the order EChart runs on a resize, then on a new option: old hook out, new hook in
    dispose()
    dispose = hook(chart)
    chart.setOption(option, true)
    expect(() => dispose()).not.toThrow()
    expect(() => hook(chart)).not.toThrow()
    expect(chart.renderToSVGString()).toContain("4 MW")
    chart.dispose()
  })
})
