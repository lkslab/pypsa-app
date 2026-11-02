import { describe, expect, it } from "vitest"
import {
  MAX_RADIUS_PX,
  MAX_WIDTH_PX,
  branchWidth,
  legendReferences,
  maxVisibleTotal,
  radiusFor,
} from "./glyphs"

describe("radiusFor", () => {
  it("is area-true: radius doubles (area quadruples) when the value quadruples", () => {
    const base = radiusFor(10, 100, MAX_RADIUS_PX)
    const quadrupled = radiusFor(40, 100, MAX_RADIUS_PX)
    expect(quadrupled).toBeCloseTo(2 * base)
  })

  it("reaches maxRadiusPx at the max total", () => {
    expect(radiusFor(100, 100, MAX_RADIUS_PX)).toBe(MAX_RADIUS_PX)
  })

  it("is 0 when total is 0", () => {
    expect(radiusFor(0, 100, MAX_RADIUS_PX)).toBe(0)
  })

  it("is 0 when maxTotal is 0", () => {
    expect(radiusFor(10, 0, MAX_RADIUS_PX)).toBe(0)
  })
})

describe("maxVisibleTotal", () => {
  const totals = [5, 50, 500]

  it("takes the largest among the visible totals, ignoring invisible ones", () => {
    expect(maxVisibleTotal(totals, [true, true, false])).toBe(50)
  })

  it("falls back to the global max when nothing is visible", () => {
    expect(maxVisibleTotal(totals, [false, false, false])).toBe(500)
  })

  it("is 0 with no totals at all", () => {
    expect(maxVisibleTotal([], [])).toBe(0)
  })
})

describe("branchWidth", () => {
  it("is sqrt-scaled against the max, reaching maxWidthPx at the max", () => {
    expect(branchWidth(10, 10, MAX_WIDTH_PX)).toBeCloseTo(MAX_WIDTH_PX)
    expect(branchWidth(2.5, 10, MAX_WIDTH_PX)).toBeCloseTo(MAX_WIDTH_PX / 2)
  })

  it("never drops below 1px", () => {
    expect(branchWidth(0.0001, 10, MAX_WIDTH_PX)).toBe(1)
  })

  it("is exactly 1px for a null value or a non-positive max", () => {
    expect(branchWidth(null, 10, MAX_WIDTH_PX)).toBe(1)
    expect(branchWidth(5, 0, MAX_WIDTH_PX)).toBe(1)
  })
})

describe("legendReferences", () => {
  it("steps the circles along the 1-2-5 ladder floor of the max and its quarter", () => {
    const refs = legendReferences(130, MAX_RADIUS_PX, 0, MAX_WIDTH_PX)
    expect(refs.circles.map((c) => c.value)).toEqual([100, 20])
    expect(refs.circles[0]!.radiusPx).toBeCloseTo(31.574, 3)
    expect(refs.circles[1]!.radiusPx).toBeCloseTo(14.12, 3)
  })

  it("floors across decades: 0.3 lands on 0.2, 7000 on 5000", () => {
    expect(legendReferences(0.3, MAX_RADIUS_PX, 0, MAX_WIDTH_PX).circles[0]!.value).toBe(0.2)
    expect(legendReferences(7000, MAX_RADIUS_PX, 0, MAX_WIDTH_PX).circles[0]!.value).toBe(5000)
  })

  it("has no circles for a non-positive max total", () => {
    expect(legendReferences(0, MAX_RADIUS_PX, 0, MAX_WIDTH_PX).circles).toEqual([])
  })

  it("sizes the line reference from the branch ladder floor, null when there is no branch max", () => {
    const refs = legendReferences(100, MAX_RADIUS_PX, 30, MAX_WIDTH_PX)
    expect(refs.line).toEqual({ value: 20, widthPx: expect.closeTo(6.532, 3) })
    expect(legendReferences(100, MAX_RADIUS_PX, 0, MAX_WIDTH_PX).line).toBeNull()
  })
})
