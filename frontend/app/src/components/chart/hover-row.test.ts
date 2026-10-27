import { describe, expect, it } from "vitest"
import { boldRow, hoverStateFor, trackHoveredSeries } from "./hover-row"

type Handler = (event: { componentType?: string; seriesIndex?: number }) => void

/** A chart with one card of three rows shown, whose events the test fires by hand. */
function stubChart() {
  const dom = document.createElement("div")
  dom.innerHTML = [0, 1, 2].map((i) => `<div data-series="${i}">row ${i}</div>`).join("")
  const handlers = new Map<string, Handler>()
  const chart = {
    getDom: () => dom,
    on: (name: string, handler: Handler) => handlers.set(name, handler),
    off: (name: string) => handlers.delete(name),
  }
  const weights = () => [...dom.querySelectorAll<HTMLElement>("[data-series]")].map((row) => row.style.fontWeight)
  const fire = (name: string, event: Parameters<Handler>[0] = {}) => handlers.get(name)?.(event)
  return { chart, weights, fire, handlers }
}

describe("trackHoveredSeries", () => {
  it("bolds the row of the series under the pointer and clears it when the pointer leaves", () => {
    const { chart, weights, fire } = stubChart()
    const state = {}
    trackHoveredSeries(chart as never, state)

    fire("mouseover", { componentType: "series", seriesIndex: 1 })
    expect(weights()).toEqual(["", "600", ""])
    expect(state).toEqual({ series: 1 })

    fire("mouseover", { componentType: "series", seriesIndex: 2 })
    expect(weights()).toEqual(["", "", "600"])

    fire("globalout")
    expect(weights()).toEqual(["", "", ""])
    expect(state).toEqual({ series: undefined })
  })

  it("ignores a hover off the series (a legend, an axis)", () => {
    const { chart, weights, fire } = stubChart()
    trackHoveredSeries(chart as never, {})
    fire("mouseover", { componentType: "legend" })
    expect(weights()).toEqual(["", "", ""])
  })

  it("lets go of the chart's events", () => {
    const { chart, handlers } = stubChart()
    const untrack = trackHoveredSeries(chart as never, {})
    untrack()
    expect(handlers.size).toBe(0)
  })
})

describe("hoverStateFor", () => {
  it("is one state per bound option", () => {
    const option = {}
    expect(hoverStateFor(option)).toBe(hoverStateFor(option))
    expect(hoverStateFor({})).not.toBe(hoverStateFor(option))
  })
})

describe("boldRow", () => {
  it("bolds nothing without a series", () => {
    const dom = document.createElement("div")
    dom.innerHTML = `<div data-series="0" style="font-weight:600">a</div>`
    boldRow(dom, undefined)
    expect(dom.querySelector<HTMLElement>("[data-series]")?.style.fontWeight).toBe("")
  })
})
