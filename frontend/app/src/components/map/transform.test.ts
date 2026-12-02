/** maplibre 6 has no `Map.transform`, which deck's interleaved overlay reads on every frame. */
import type { Map as MaplibreMap } from "maplibre-gl"
import { describe, expect, it } from "vitest"
import { exposeTransform } from "./host"

describe("exposeTransform", () => {
  it("serves the painter's transform where the map has none", () => {
    const transform = { height: 673 }
    const map = { painter: { transform } } as unknown as MaplibreMap
    exposeTransform(map)
    expect((map as unknown as { transform: unknown }).transform).toBe(transform)
  })

  it("leaves a map that still has its own transform alone", () => {
    const own = { height: 1 }
    const map = { transform: own, painter: { transform: { height: 2 } } } as unknown as MaplibreMap
    exposeTransform(map)
    expect((map as unknown as { transform: unknown }).transform).toBe(own)
  })
})
