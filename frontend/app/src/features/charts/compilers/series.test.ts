import { describe, expect, it } from "vitest"
import { stackMagnitude, type Frame } from "./series"

describe("stackMagnitude", () => {
  it("sums the whole stack when there is no x column", () => {
    const frame: Frame = {
      columns: ["carrier", "value"],
      rows: [
        ["gas", 300],
        ["wind", 400],
        ["solar", -50],
      ],
    }
    const enc = { x: null, series: "carrier", time: false, facet: null, layout: "overlay" as const }
    expect(stackMagnitude(frame, enc)).toBe(700)
  })
})
