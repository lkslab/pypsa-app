import { describe, expect, it } from "vitest"
import type { EChartsOption } from "echarts"
import fixture from "@fixtures/echarts_patches.json"
import { applyPatch, filterPatch } from "./patch"

interface Fixture {
  accepted: { name: string; patch: Record<string, unknown> }[]
  refused: { name: string; patch: Record<string, unknown>; path: string }[]
}
const cases = fixture as unknown as Fixture

describe("filterPatch parity with the backend", () => {
  it.each(cases.accepted)("keeps every path of $name", ({ patch }) => {
    const { dropped } = filterPatch(patch)
    expect(dropped).toEqual([])
  })

  it.each(cases.refused)("drops $path for $name", ({ patch, path }) => {
    expect(filterPatch(patch).dropped).toContain(path)
  })

  it("keeps the rest when one leaf is refused", () => {
    const { kept, dropped } = filterPatch({
      series: [{ name: "wind", symbol: "nope", symbolSize: 4 }],
    })
    expect(dropped).toEqual(["series[0].symbol"])
    expect(kept).toEqual({ series: [{ name: "wind", symbolSize: 4 }] })
  })
})

const option = (): EChartsOption => ({
  legend: { show: true },
  grid: [{ left: 1 }, { left: 2 }],
  xAxis: { type: "category" },
  yAxis: [{ type: "value" }, { type: "value" }],
  series: [
    { name: "wind", type: "line", data: [1] },
    { name: "solar", type: "line", data: [2] },
  ],
})

describe("filterPatch edge cases", () => {
  it("refuses keys that only exist on Object.prototype", () => {
    for (const key of ["constructor", "toString", "valueOf", "hasOwnProperty"]) {
      const { kept, dropped } = filterPatch({ [key]: "x" })
      expect(Object.keys(kept)).toEqual([])
      expect(dropped).toEqual([key])
    }
  })

  it("drops a series entry whose name was refused", () => {
    const { kept } = filterPatch({ series: [{ name: "<b>", itemStyle: { color: "red" } }] })
    expect(kept.series ?? []).toEqual([])
    const out = applyPatch({ series: [{ type: "line" }] } as EChartsOption, {
      series: [{ name: "<b>", itemStyle: { color: "red" } }],
    })
    expect(out.series).toEqual([{ type: "line" }])
  })

  it("reports nothing dropped for an empty patch", () => {
    expect(filterPatch({})).toEqual({ kept: {}, dropped: [] })
  })
})

describe("applyPatch", () => {
  it("lands a dashed lineStyle on its series only", () => {
    const out = applyPatch(option(), { series: [{ name: "wind", lineStyle: { type: "dashed" } }] })
    const series = out.series as { lineStyle?: unknown }[]
    expect(series[0].lineStyle).toEqual({ type: "dashed" })
    expect(series[1].lineStyle).toBeUndefined()
  })

  it("hits the second yAxis by index", () => {
    const out = applyPatch(option(), { yAxis: [{ type: "bogus" }, { min: 5 }] })
    expect(out.yAxis).toEqual([{ type: "value" }, { type: "value", min: 5 }])
  })

  it("treats a single xAxis object as entry 0 and keeps its shape", () => {
    const out = applyPatch(option(), { xAxis: { name: "Hour" } })
    expect(out.xAxis).toEqual({ type: "category", name: "Hour" })
  })

  it("patches every grid entry", () => {
    const out = applyPatch(option(), { grid: { left: 50 } })
    expect(out.grid).toEqual([{ left: 50 }, { left: 50 }])
  })

  it("drops a series entry without a match", () => {
    const out = applyPatch(option(), { series: [{ name: "gas", symbol: "circle" }] })
    expect(out.series).toEqual(option().series)
  })

  it("replaces leaf arrays", () => {
    const base = option()
    ;(base.series as { markLine?: unknown }[])[0].markLine = { data: [{ yAxis: 1 }, { yAxis: 2 }] }
    const out = applyPatch(base, { series: [{ name: "wind", markLine: { data: [{ yAxis: 9 }] } }] })
    expect((out.series as { markLine: unknown }[])[0].markLine).toEqual({ data: [{ yAxis: 9 }] })
  })

  it("leaves the legend untouched and does not mutate the input", () => {
    const base = option()
    const out = applyPatch(base, { legend: { show: false }, animation: false })
    expect(out.legend).toEqual({ show: true })
    expect(out.animation).toBe(false)
    expect(base.animation).toBeUndefined()
  })

  it("returns the option when there is no patch", () => {
    expect(applyPatch(option(), null)).toEqual(option())
  })
})
