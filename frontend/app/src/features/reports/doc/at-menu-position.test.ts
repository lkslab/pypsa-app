/**
 * `clampX`'s pure clamp math, the fix keeping the `@` picker's floating-ui popup inside the
 * viewport at narrow widths. Exercised directly rather than through `clampToViewport.fn`,
 * which takes a full floating-ui `MiddlewareState`.
 */
import { describe, expect, it } from "vitest"
import { clampX } from "./extensions"

describe("clampX", () => {
  it("leaves x untouched when the popup already fits", () => {
    expect(clampX(100, 320, 1024)).toBe(100)
  })

  it("pulls x back from the right edge on a narrow viewport", () => {
    // A 320px-wide popup opened at x=300 on a 375px viewport would run to x=620,
    // well past the 375px edge.
    expect(clampX(300, 320, 375)).toBe(375 - 320 - 8)
  })

  it("keeps x at least 8px from the left edge", () => {
    expect(clampX(-40, 320, 375)).toBe(8)
  })

  it("falls back to the left margin when the popup is wider than the viewport minus margins", () => {
    expect(clampX(0, 400, 375)).toBe(8)
  })
})
