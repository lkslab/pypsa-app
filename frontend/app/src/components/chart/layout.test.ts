import { describe, expect, it } from "vitest"
import { layoutOption } from "./layout"
import type { EChartsOption } from "./EChart"

describe("layoutOption", () => {
  it("drops containLabel and replaces a single grid with the band grid", () => {
    const bound = layoutOption({ grid: { containLabel: true, top: 28 } })
    expect(bound.grid).toEqual({
      left: 8,
      right: 8,
      top: 8,
      bottom: 8,
      outerBoundsMode: "auto",
      outerBoundsContain: "all",
      outerBounds: { left: 8, right: 8, top: 8, bottom: 8 },
    })
  })

  it("normalizes a legend's position and keeps its content keys", () => {
    const bound = layoutOption({
      legend: { bottom: 10, orient: "vertical", data: ["Gas", "Wind"] },
    })
    expect(bound.legend).toEqual({
      data: ["Gas", "Wind"],
      type: "scroll",
      orient: "horizontal",
      top: 0,
      left: "center",
    })
    // A legend reserves the top band for the grid.
    expect((bound.grid as { top: number }).top).toBe(8 + 32)
  })

  it("bands a slider dataZoom and grows the grid bottom, leaving inside entries alone", () => {
    const inside = { type: "inside", start: 0, end: 50 }
    const bound = layoutOption({
      dataZoom: [{ type: "slider", start: 0, end: 50, top: 20 }, inside],
    })
    expect(bound.dataZoom).toEqual([
      { type: "slider", start: 0, end: 50, left: 8, right: 8, bottom: 4, height: 24 },
      inside,
    ])
    expect((bound.grid as { bottom: number }).bottom).toBe(8 + 40)
  })

  it("treats a type-less dataZoom entry as a slider, ECharts' own default", () => {
    const bound = layoutOption({ dataZoom: { start: 0, end: 50, top: 20 } })
    expect(bound.dataZoom).toEqual({ start: 0, end: 50, left: 8, right: 8, bottom: 4, height: 24 })
    expect((bound.grid as { bottom: number }).bottom).toBe(8 + 40)
  })

  it("gives the grid EDGE top and bottom when there is no legend and no slider", () => {
    const bound = layoutOption({})
    expect(bound.grid).toEqual({
      left: 8,
      right: 8,
      top: 8,
      bottom: 8,
      outerBoundsMode: "auto",
      outerBoundsContain: "all",
      outerBounds: { left: 8, right: 8, top: 8, bottom: 8 },
    })
  })

  it("keeps each grid's own rect for multiple grids, dropping containLabel", () => {
    const bound = layoutOption({
      grid: [
        { left: "5%", right: "55%", top: 20, containLabel: true },
        { left: "55%", right: "5%", top: 20, containLabel: true },
      ],
    })
    expect(bound.grid).toEqual([
      {
        left: "5%",
        right: "55%",
        top: 20,
        outerBoundsContain: "all",
        outerBounds: { left: 8, right: 8, top: 8, bottom: 8 },
      },
      {
        left: "55%",
        right: "5%",
        top: 20,
        outerBoundsContain: "all",
        outerBounds: { left: 8, right: 8, top: 8, bottom: 8 },
      },
    ])
  })

  it("removes title", () => {
    const bound = layoutOption({ title: { text: "x" }, series: [] })
    expect(bound).not.toHaveProperty("title")
  })

  it("contains a template's panel grid in its own rect", () => {
    const bound = layoutOption({
      grid: [
        { id: "panel-0", left: "2%", width: "40%", top: 60, containLabel: true },
        { left: "55%", top: 20, containLabel: true },
      ],
      series: [],
    })
    expect((bound.grid as Record<string, unknown>[])[0]).toEqual({
      id: "panel-0",
      left: "2%",
      width: "40%",
      top: 60,
      outerBoundsMode: "same",
      outerBoundsContain: "all",
    })
    expect((bound.grid as Record<string, unknown>[])[1]).toHaveProperty("outerBounds")
  })

  it("keeps a lone panel grid's own rect", () => {
    const bound = layoutOption({ grid: { id: "panel-0", left: "2%", top: 68 }, series: [] })
    expect(bound.grid).toEqual([
      { id: "panel-0", left: "2%", top: 68, outerBoundsMode: "same", outerBoundsContain: "all" },
    ])
  })

  it("keeps a template's panel titles and drops the rest", () => {
    const bound = layoutOption({
      title: [
        { id: "panel-capex", text: "Investment", subtext: "EUR/kW" },
        { text: "figure header" },
        { id: "other", text: "x" },
      ],
      series: [],
    })
    expect(bound.title).toEqual([{ id: "panel-capex", text: "Investment", subtext: "EUR/kW" }])
  })

  it("does not mutate the input option", () => {
    const input: EChartsOption = {
      title: { text: "x" },
      grid: { containLabel: true },
      legend: { orient: "vertical" },
      dataZoom: [{ type: "slider", top: 20 }],
    }
    layoutOption(input)
    expect(input).toHaveProperty("title")
    expect((input.grid as { containLabel: boolean }).containLabel).toBe(true)
    expect((input.legend as { orient: string }).orient).toBe("vertical")
    expect((input.dataZoom as { top: number }[])[0].top).toBe(20)
  })
})
