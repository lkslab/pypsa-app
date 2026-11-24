import { describe, expect, it } from "vitest"
import { ellipsePixels, labelAnchor } from "./graph-sectors"

const toPixel = ([x, y]: [number, number]) => [2 * x + 10, 3 * y + 20]

describe("ellipsePixels", () => {
  it("maps the centre and scales the radii by each axis factor", () => {
    expect(ellipsePixels({ cx: 5, cy: 4, rx: 10, ry: 2 }, toPixel)).toEqual({
      cx: 20,
      cy: 32,
      rx: 20,
      ry: 6,
    })
  })

  it("keeps the radii positive when an axis is flipped", () => {
    const flipped = ([x, y]: [number, number]) => [-x, y]
    expect(ellipsePixels({ cx: 0, cy: 0, rx: 4, ry: 1 }, flipped)).toMatchObject({ rx: 4, ry: 1 })
  })
})

describe("labelAnchor", () => {
  it("sits at 45 degrees up-left on the ellipse, pushed outward", () => {
    const { x, y } = labelAnchor({ cx: 100, cy: 100, rx: 50, ry: 30 })
    expect(x).toBeLessThan(100 - 50 * Math.SQRT1_2)
    expect(y).toBeLessThan(100 - 30 * Math.SQRT1_2)
    expect(100 - x - 50 * Math.SQRT1_2).toBeCloseTo(100 - y - 30 * Math.SQRT1_2)
  })
})
