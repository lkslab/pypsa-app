import { describe, expect, it } from "vitest"
import { geoScale, pieBbox, pieRadius, PIE_MAX_RADIUS_PX, PIE_MIN_RADIUS_PX } from "./geo-style"

describe("geoScale", () => {
  it("makes a diverging range symmetric", () => {
    const scale = geoScale({ values: [-2, 8], unit: "MW" })
    expect(scale.low).toBe(-8)
    expect(scale.high).toBe(8)
    expect(scale.kind).toBe("ramp")
  })

  it("gives null outside a set range", () => {
    const scale = geoScale({ values: [0, 100], unit: "MW", range: [0, 10] })
    expect(scale.colorOf(5)).not.toBeNull()
    expect(scale.colorOf(11)).toBeNull()
    expect(scale.colorOf(-1)).toBeNull()
  })

  it("keeps values beyond the band edges on the end colours", () => {
    const scale = geoScale({ values: [0, 10], unit: null, bands: [0, 5, 10] })
    expect(scale.kind).toBe("bands")
    expect(scale.colorOf(-100)).toBe(scale.colors[0])
    expect(scale.colorOf(100)).toBe(scale.colors[scale.colors.length - 1])
  })
})

describe("pieBbox", () => {
  it("pads a single bus by at least 1.5 degrees of longitude and 1 of latitude", () => {
    const [west, south, east, north] = pieBbox([{ bus: "a", lon: 10, lat: 50, slices: [] }])
    expect(10 - west).toBeGreaterThanOrEqual(1.5)
    expect(east - 10).toBeGreaterThanOrEqual(1.5)
    expect(50 - south).toBeGreaterThanOrEqual(1)
    expect(north - 50).toBeGreaterThanOrEqual(1)
  })
})

describe("pieRadius", () => {
  it("is floored and capped", () => {
    expect(pieRadius(0, 10)).toBe(PIE_MIN_RADIUS_PX)
    expect(pieRadius(10, 10)).toBe(PIE_MAX_RADIUS_PX)
  })
})
