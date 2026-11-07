/** The map section's state tiers. */
import { describe, expect, it } from "vitest"
import { MAP_FIELDS, MAP_SCRATCH } from "./fields"

const cameraCodec = MAP_FIELDS.find(
  (f): f is Extract<(typeof MAP_FIELDS)[number], { name: "v" }> => f.name === "v",
)!.codec

describe("cameraCodec", () => {
  it("round-trips a viewport quantized to 3/3/1 decimals", () => {
    const raw = cameraCodec.format({ center: [10.12345, 50.98765], zoom: 6.44 })
    expect(raw).toBe("10.123,50.988,6.4")
    expect(cameraCodec.parse(raw)).toEqual({ center: [10.123, 50.988], zoom: 6.4 })
  })

  it("formats the unset camera as an empty string", () => {
    expect(cameraCodec.format(null)).toBe("")
  })

  it("rejects a two-part value and an out-of-range latitude", () => {
    expect(cameraCodec.parse("10.1,50.2")).toBeNull()
    expect(cameraCodec.parse("10.1,91,5")).toBeNull()
  })
})

describe("MAP_FIELDS", () => {
  const field = (name: string) => MAP_FIELDS.find((f) => f.name === name)

  it("replaces history for the camera and pushes it for hidden layers", () => {
    expect(field("v")).toMatchObject({ history: "replace", default: null })
    expect(field("hidden")).toMatchObject({ history: "push", default: [] })
    expect(field("hiddencarriers")).toMatchObject({ history: "push", default: [] })
    expect(field("geometry")).toMatchObject({ history: "push", default: false })
  })
})

describe("MAP_SCRATCH", () => {
  it("drops a stale basemap key and keeps the live ones", () => {
    expect(MAP_SCRATCH.parse({ selection: ["a"], branch: "Line:L1", basemap: "dark" })).toEqual({
      selection: ["a"],
      branch: "Line:L1",
    })
  })

  it("rejects a non-list selection", () => {
    expect(MAP_SCRATCH.parse({ selection: "a" })).toBeNull()
  })
})
