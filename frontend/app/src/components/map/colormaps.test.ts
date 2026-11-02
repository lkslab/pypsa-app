import { describe, expect, it } from "vitest"
import { COLORMAPS, colorScale, parseColormap } from "./colormaps"

describe("COLORMAPS", () => {
  it("lists the four matplotlib maps, viridis first", () => {
    expect(COLORMAPS).toEqual(["viridis", "plasma", "inferno", "magma"])
  })
})

describe("parseColormap", () => {
  it("is null for an unknown or empty name", () => {
    expect(parseColormap("x")).toBeNull()
    expect(parseColormap("")).toBeNull()
  })

  it("passes a known colormap through", () => {
    expect(parseColormap("magma")).toBe("magma")
  })
})

describe("colorScale", () => {
  const ends = {
    viridis: { min: [68, 1, 84], max: [253, 231, 37] },
    plasma: { min: [13, 8, 135], max: [240, 249, 33] },
    inferno: { min: [0, 0, 4], max: [252, 255, 164] },
    magma: { min: [0, 0, 4], max: [252, 253, 191] },
  } as const

  it.each(COLORMAPS)("%s maps rgb(min) and rgb(max) to its end anchors", (cmap) => {
    const scale = colorScale([0, 10], cmap)!
    expect(scale.rgb(0)).toEqual(ends[cmap].min)
    expect(scale.rgb(10)).toEqual(ends[cmap].max)
  })

  it("takes the domain from the non-null finite values", () => {
    const scale = colorScale([null, 1, Number.NaN, 5, Number.POSITIVE_INFINITY, 3], "viridis")!
    expect(scale.min).toBe(1)
    expect(scale.max).toBe(5)
  })

  it("interpolates between two table stops for a value part-way between them", () => {
    // v=1 lands half-way between viridis stops 0 and 1.
    const scale = colorScale([0, 30], "viridis")!
    expect(scale.rgb(1)).toEqual([70, 14, 96])
  })

  it("clamps a value outside the domain instead of extrapolating", () => {
    const scale = colorScale([0, 10], "viridis")!
    expect(scale.rgb(-1000)).toEqual(scale.rgb(0))
    expect(scale.rgb(1000)).toEqual(scale.rgb(10))
  })

  it("maps every value to the middle colour when the domain is degenerate", () => {
    const scale = colorScale([5, 5, 5], "magma")!
    expect(scale.min).toBe(5)
    expect(scale.max).toBe(5)
    const middle = scale.rgb(5)
    expect(scale.rgb(-999)).toEqual(middle)
    expect(scale.rgb(999)).toEqual(middle)
  })

  it("is null when no value is finite, so a host can tell no data from all zeros", () => {
    expect(colorScale([null, Number.NaN, Number.POSITIVE_INFINITY], "viridis")).toBeNull()
    expect(colorScale([], "viridis")).toBeNull()
  })

  it("builds a gradient string spanning the colormap's end colours", () => {
    const scale = colorScale([0, 10], "viridis")!
    expect(scale.gradient).toMatch(/^linear-gradient\(to right, /)
    expect(scale.gradient).toContain("rgb(68, 1, 84) 0%")
    expect(scale.gradient).toContain("rgb(253, 231, 37) 100%")
  })
})
