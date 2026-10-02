import { describe, expect, it } from "vitest"
import { GEOMETRY, cornerAt, cornersAt, noseAt, type Point } from "./thinking-geometry"

const near = (a: Point, b: Point) => Math.hypot(a[0] - b[0], a[1] - b[1]) < 0.01
const onNose = (corners: Point[], j: number) => corners.some((c) => near(c, noseAt(j)))
const lerp = (a: number, b: number, t: number) => a + (b - a) * t
const T = [0, 0.25, 0.5, 0.75, 1]

/** The corner that stays put in the stairs' frame over a whole phase. */
function pivotHolds(alpha: [number, number], theta: [number, number], step: number, j: number) {
  for (const t of T) {
    const corners = cornerAt(lerp(...alpha, t), lerp(...theta, t), step)
    expect(onNose(corners, j)).toBe(true)
  }
}

describe("thinking roll geometry", () => {
  it("stays within 0.25 px of the favicon's dot centres at rest", () => {
    cornersAt(0).forEach((c, i) => {
      expect(Math.hypot(c[0] - GEOMETRY.corners[i][0], c[1] - GEOMETRY.corners[i][1])).toBeLessThan(0.25)
    })
  })

  it("starts flat on the bottom floor and tips onto stair nose 1", () => {
    const start = cornerAt(0, 30, 0)
    expect(near(start[2], noseAt(0))).toBe(true)
    expect(start[1][1]).toBeCloseTo(noseAt(0)[1], 2)

    pivotHolds([0, 90], [30, 120], 0, 0)
    const end = cornerAt(90, 120, 0)
    expect(onNose(end, 0) && onNose(end, 1)).toBe(true)
  })

  it("climbs one nose per loop step, continuous across steps", () => {
    for (let k = 1; k <= 4; k++) {
      const alpha = 90 + 120 * (k - 1)
      const start = cornerAt(alpha, 0, k)
      cornerAt(alpha, 120, k - 1).forEach((c, i) => expect(near(c, start[i])).toBe(true))
      pivotHolds([alpha, alpha + 120], [0, 120], k, k)
      const end = cornerAt(alpha + 120, 120, k)
      expect(onNose(end, k) && onNose(end, k + 1)).toBe(true)
    }
  })

  it("lands at the rest pose with its base on the top landing", () => {
    for (const step of [1, 3]) {
      pivotHolds([90, 240], [0, 150], step, step)
      for (const c of cornersAt(0)) expect(cornersAt(240).some((r) => near(r, c))).toBe(true)
      const [x, y] = noseAt(step)
      const end = cornerAt(240, 150, step)
      expect(onNose(end, step)).toBe(true)
      expect(end.some((c) => near(c, [x + GEOMETRY.R * Math.sqrt(3), y]))).toBe(true)
    }
  })
})
