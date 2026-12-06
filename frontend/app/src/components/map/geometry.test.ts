import { describe, expect, it } from "vitest"
import { boundsOf, lassoHits, unionBounds } from "./geometry"
import type { LngLat } from "./scene"

const square = [
  { id: "A", position: [0, 0] as LngLat },
  { id: "B", position: [10, 0] as LngLat },
  { id: "C", position: [10, 10] as LngLat },
  { id: "D", position: [0, 10] as LngLat },
  { id: "E", position: [20, 20] as LngLat },
]

describe("lassoHits", () => {
  it("returns the ids of the enclosed points, in input order", () => {
    const poly: LngLat[] = [
      [-1, -1],
      [11, -1],
      [11, 11],
      [-1, 11],
    ]
    expect(lassoHits(square, poly)).toEqual(["A", "B", "C", "D"])
  })

  it("skips a point inside the polygon's box but outside the polygon", () => {
    const triangle: LngLat[] = [
      [0, 0],
      [10, 0],
      [5, 10],
    ]
    const points = [
      { id: "in", position: [5, 3] as LngLat },
      { id: "corner", position: [9, 9] as LngLat },
    ]
    expect(lassoHits(points, triangle)).toEqual(["in"])
  })

  it("skips a point touching the polygon's far edge from outside", () => {
    const poly: LngLat[] = [
      [0, 0],
      [10, 0],
      [10, 10],
      [0, 10],
    ]
    const points = [{ id: "east", position: [10, 5] as LngLat }]
    expect(lassoHits(points, poly)).toEqual([])
  })

  it("is empty for an empty polygon", () => {
    expect(lassoHits(square, [])).toEqual([])
  })
})

describe("boundsOf", () => {
  it("spans every position", () => {
    expect(boundsOf(square.map((p) => p.position))).toEqual({
      west: 0,
      south: 0,
      east: 20,
      north: 20,
    })
  })

  it("is null with no positions", () => {
    expect(boundsOf([])).toBeNull()
  })
})

describe("unionBounds", () => {
  it("spans every box", () => {
    expect(
      unionBounds([
        { west: 0, south: 0, east: 5, north: 5 },
        { west: -3, south: 2, east: 4, north: 9 },
      ]),
    ).toEqual({ west: -3, south: 0, east: 5, north: 9 })
  })

  it("is null with no boxes", () => {
    expect(unionBounds([])).toBeNull()
  })
})
