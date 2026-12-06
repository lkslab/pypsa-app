import { describe, expect, it } from "vitest"
import type { Scene } from "@/components/map"
import { withOpacity } from "./opacity"

describe("withOpacity", () => {
  it("sets alpha on rasters, shapes and points and keeps the pixel buffer", () => {
    const pixels = new Uint8ClampedArray(4)
    const scene = {
      points: [{ id: "p", alpha: 1 }],
      lines: [],
      rasters: [{ id: "r", pixels, alpha: 1 }],
      shapes: [{ id: "s", alpha: 1 }],
      hidden: new Set(),
    } as unknown as Scene
    const next = withOpacity(scene, 0.3)
    expect(next.rasters[0]!.alpha).toBe(0.3)
    expect(next.rasters[0]!.pixels).toBe(pixels)
    expect(next.shapes[0]!.alpha).toBe(0.3)
    expect(next.points[0]!.alpha).toBe(0.3)
  })
})
