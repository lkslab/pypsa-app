import type { ECharts } from "echarts"
import { describe, expect, it } from "vitest"
import { SERIES_ROW_ATTRIBUTE, trackHoverRow } from "./hover-row"

function fakeChart() {
  const dom = document.createElement("div")
  dom.innerHTML = [0, 1, 2]
    .map((i) => `<div ${SERIES_ROW_ATTRIBUTE}="${i}">row ${i}</div>`)
    .join("")
  const handlers = new Map<string, Set<(e: unknown) => void>>()
  const chart = {
    getDom: () => dom,
    on: (name: string, fn: (e: unknown) => void) => {
      handlers.set(name, (handlers.get(name) ?? new Set()).add(fn))
    },
    off: (name: string, fn: (e: unknown) => void) => handlers.get(name)?.delete(fn),
  }
  const emit = (name: string, event: unknown = {}) => handlers.get(name)?.forEach((fn) => fn(event))
  const weights = () =>
    [...dom.querySelectorAll<HTMLElement>(`[${SERIES_ROW_ATTRIBUTE}]`)].map(
      (r) => r.style.fontWeight,
    )
  return { chart: chart as unknown as ECharts, emit, weights, handlers, dom }
}

describe("trackHoverRow", () => {
  it("bolds only the hovered series row and clears on globalout", () => {
    const { chart, emit, weights } = fakeChart()
    trackHoverRow(chart)
    emit("mouseover", { seriesIndex: 2 })
    expect(weights()).toEqual(["", "", "600"])
    emit("globalout")
    expect(weights()).toEqual(["", "", ""])
  })

  it("clears on mouseout", () => {
    const { chart, emit, weights } = fakeChart()
    trackHoverRow(chart)
    emit("mouseover", { seriesIndex: 0 })
    emit("mouseout")
    expect(weights()).toEqual(["", "", ""])
  })

  it("re-bolds the hovered series after the tooltip replaces its rows", () => {
    const { chart, emit, weights, dom } = fakeChart()
    trackHoverRow(chart)
    emit("mouseover", { seriesIndex: 1 })
    dom.innerHTML = [0, 1, 2]
      .map((i) => `<div ${SERIES_ROW_ATTRIBUTE}="${i}">new ${i}</div>`)
      .join("")
    expect(weights()).toEqual(["", "", ""])
    emit("showTip")
    expect(weights()).toEqual(["", "600", ""])
  })

  it("does not re-bold after the pointer left the series", () => {
    const { chart, emit, weights } = fakeChart()
    trackHoverRow(chart)
    emit("mouseover", { seriesIndex: 1 })
    emit("globalout")
    emit("showTip")
    expect(weights()).toEqual(["", "", ""])
  })

  it("removes its handlers on unsubscribe", () => {
    const { chart, emit, weights, handlers } = fakeChart()
    trackHoverRow(chart)()
    emit("mouseover", { seriesIndex: 1 })
    expect(weights()).toEqual(["", "", ""])
    for (const set of handlers.values()) expect(set.size).toBe(0)
  })
})
