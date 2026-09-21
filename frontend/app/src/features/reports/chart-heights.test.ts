import { describe, expect, it } from "vitest"
import { chartHeight, CHART_HEIGHTS } from "./chart-heights"

describe("chartHeight", () => {
  it("uses the width class's own height, unstacked", () => {
    expect(chartHeight("full", false)).toBe(420)
    expect(chartHeight("2/3", false)).toBe(380)
    expect(chartHeight("1/2", false)).toBe(340)
    expect(chartHeight("1/3", false)).toBe(280)
  })

  it("keeps full/2/3/1/2 at their own height when stacked", () => {
    expect(chartHeight("full", true)).toBe(CHART_HEIGHTS.full)
    expect(chartHeight("2/3", true)).toBe(CHART_HEIGHTS["2/3"])
    expect(chartHeight("1/2", true)).toBe(CHART_HEIGHTS["1/2"])
  })

  it("bumps a stacked 1/3 to the 1/2 height", () => {
    expect(chartHeight("1/3", true)).toBe(CHART_HEIGHTS["1/2"])
    expect(chartHeight("1/3", true)).toBe(340)
  })
})
