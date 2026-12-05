import { describe, expect, it } from "vitest"
import { formatQuantity, meterLabel } from "./meters"

describe("meterLabel", () => {
  it("names each meter", () => {
    expect(meterLabel("llm")).toBe("Assistant")
    expect(meterLabel("compute")).toBe("Compute")
    expect(meterLabel("exec")).toBe("Tool calls")
  })
})

describe("formatQuantity", () => {
  it("compacts tokens", () => {
    expect(formatQuantity(48_200, "token")).toBe("48k tokens")
    expect(formatQuantity(900, "token")).toBe("900 tokens")
  })

  it("turns core-seconds into core-hours with one decimal", () => {
    expect(formatQuantity(5400, "core_second")).toBe("1.5 core-h")
    expect(formatQuantity(0, "core_second")).toBe("0.0 core-h")
  })

  it("falls back to the number and the unit", () => {
    expect(formatQuantity(1234, "call")).toBe("1,234 call")
  })

  it("shows a bare number without a unit", () => {
    expect(formatQuantity(3, null)).toBe("3")
  })
})
