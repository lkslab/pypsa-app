import { describe, expect, it } from "vitest"
import { formatCompact, formatQuantity } from "./format"

describe("formatCompact", () => {
  it("prints three significant digits with separators", () => {
    expect(formatCompact(1234.5)).toBe("1,230")
    expect(formatCompact(0.04567)).toBe("0.0457")
    expect(formatCompact(0)).toBe("0")
    expect(formatCompact(-98765)).toBe("-98,800")
  })

  it("falls back to exponent form far out", () => {
    expect(formatCompact(2.5e16)).toBe("2.5e16")
    expect(formatCompact(1e-5)).toBe("1e-5")
  })
})

describe("formatQuantity", () => {
  it("moves the SI prefix of an energy or power unit with the magnitude", () => {
    expect(formatQuantity(1234, "MWh")).toBe("1.23 GWh")
    expect(formatQuantity(2156758815, "MWh")).toBe("2.16 PWh")
    expect(formatQuantity(620, "GWh")).toBe("620 GWh")
    expect(formatQuantity(0.5, "GW")).toBe("500 MW")
    expect(formatQuantity(3.2e6, "t_co2")).toBe("3.2 Mt_co2")
    expect(formatQuantity(5e6, "kW")).toBe("5 GW")
  })

  it("keeps other units and bare numbers compact", () => {
    expect(formatQuantity(1234567, "EUR")).toBe("1,230,000 EUR")
    expect(formatQuantity(42, null)).toBe("42")
    expect(formatQuantity(0, "MWh")).toBe("0 MWh")
  })
})
