import { describe, expect, it } from "vitest"
import type { MapGeoResponse } from "@/lib/api/client"
import { bounds, lassoHits, pointInPolygon } from "./geometry"

/** A square of four locations (A, B, C, D) plus one (E) well outside it. */
const geo = (names: string[], xs: number[], ys: number[]): MapGeoResponse => ({
  carrier: "AC",
  carriers: [],
  conversions: {},
  dropped: 0,
  units: {},
  locations: {
    name: names,
    bus: names,
    x: xs,
    y: ys,
    country: names.map(() => null),
    v_nom: names.map(() => null),
  },
  edges: {
    name: [],
    component: [],
    carrier: [],
    loc0: [],
    loc1: [],
    x0: [],
    y0: [],
    x1: [],
    y1: [],
    capacity: [],
    length: [],
    geometry: [],
  },
})

const square = geo(["A", "B", "C", "D", "E"], [0, 10, 10, 0, 20], [0, 0, 10, 10, 20])

describe("pointInPolygon", () => {
  const triangle: [number, number][] = [
    [0, 0],
    [10, 0],
    [5, 10],
  ]

  it("is true for a point inside the triangle", () => {
    expect(pointInPolygon([5, 3], triangle)).toBe(true)
  })

  it("is false for a point outside the triangle", () => {
    expect(pointInPolygon([9, 9], triangle)).toBe(false)
  })
})

describe("lassoHits", () => {
  it("returns the names of the enclosed locations", () => {
    const poly: [number, number][] = [
      [-1, -1],
      [11, -1],
      [11, 11],
      [-1, 11],
    ]
    expect(lassoHits(square, poly)).toEqual(["A", "B", "C", "D"])
  })
})

describe("bounds", () => {
  it("spans every location", () => {
    expect(bounds(square)).toEqual([
      [0, 0],
      [20, 20],
    ])
  })

  it("is null for an empty payload", () => {
    expect(bounds(geo([], [], []))).toBeNull()
  })
})
