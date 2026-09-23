import { describe, expect, it } from "vitest"
import { COLORMAPS, colorScale, NULL_RGB, parseColormap } from "./color-scale"

describe("COLORMAPS", () => {
  it("lists viridis first", () => {
    expect(COLORMAPS).toEqual(["viridis", "magma", "plasma", "cividis"])
  })
})

describe("parseColormap", () => {
  it("falls back to viridis for an empty field", () => {
    expect(parseColormap("")).toBe("viridis")
  })

  it("falls back to viridis for an unknown field", () => {
    expect(parseColormap("nope")).toBe("viridis")
  })

  it("passes through a known colormap", () => {
    expect(parseColormap("magma")).toBe("magma")
  })
})

describe("colorScale", () => {
  it("takes the domain from the non-null finite values", () => {
    const scale = colorScale([null, 1, 5, null, 3], "viridis")
    expect(scale?.min).toBe(1)
    expect(scale?.max).toBe(5)
  })

  it("ignores NaN and infinities when computing the domain", () => {
    const scale = colorScale([Number.NaN, 2, Number.POSITIVE_INFINITY, Number.NEGATIVE_INFINITY, 8], "viridis")
    expect(scale?.min).toBe(2)
    expect(scale?.max).toBe(8)
  })

  it("returns null for all-null input", () => {
    expect(colorScale([null, null], "viridis")).toBeNull()
  })

  it("returns null when nothing is finite", () => {
    expect(colorScale([null, Number.NaN], "viridis")).toBeNull()
  })

  it("maps rgb(min) to the first table stop", () => {
    const scale = colorScale([0, 10], "viridis")
    expect(scale?.rgb(0)).toEqual([68, 1, 84])
  })

  it("maps rgb(max) to the last table stop", () => {
    const scale = colorScale([0, 10], "viridis")
    expect(scale?.rgb(10)).toEqual([253, 231, 37])
  })

  it("interpolates between two table stops for a value part-way between them", () => {
    // 16 viridis stops span [0, 30], so v=1 lands half-way between stop 0
    // ([68, 1, 84]) and stop 1 ([72, 26, 108]).
    const scale = colorScale([0, 30], "viridis")
    expect(scale?.rgb(1)).toEqual([70, 14, 96])
  })

  it("clamps a value outside the domain instead of extrapolating", () => {
    const scale = colorScale([0, 10], "viridis")
    expect(scale?.rgb(-1000)).toEqual(scale?.rgb(0))
    expect(scale?.rgb(1000)).toEqual(scale?.rgb(10))
  })

  it("maps every value to the middle color when the domain is degenerate", () => {
    const scale = colorScale([5, 5, 5], "magma")
    expect(scale?.min).toBe(5)
    expect(scale?.max).toBe(5)
    const middle = scale?.rgb(5)
    expect(scale?.rgb(-999)).toEqual(middle)
    expect(scale?.rgb(999)).toEqual(middle)
  })

  it("builds a gradient string spanning the colormap's endpoint colors", () => {
    const scale = colorScale([0, 10], "viridis")
    expect(scale?.gradient).toMatch(/^linear-gradient\(to right, /)
    expect(scale?.gradient).toContain("rgb(68, 1, 84)")
    expect(scale?.gradient).toContain("rgb(253, 231, 37)")
  })
})

describe("NULL_RGB", () => {
  it("is a neutral gray", () => {
    expect(NULL_RGB).toEqual([128, 128, 128])
  })
})
