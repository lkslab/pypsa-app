import { describe, expect, it } from "vitest"
import { formatValue } from "./format"

describe("formatValue", () => {
  it("formats MW at 3 significant digits, scaling to GW", () => {
    expect(formatValue(950, "MW")).toBe("950 MW")
    expect(formatValue(12500, "MW")).toBe("12.5 GW")
  })

  it("scales to TW past the GW range", () => {
    expect(formatValue(2_500_000, "MW")).toBe("2.5 TW")
  })

  it("keeps the sign and rounds the magnitude for a negative value", () => {
    expect(formatValue(-950, "MW")).toBe("-950 MW")
    expect(formatValue(-12500, "MW")).toBe("-12.5 GW")
  })

  it("rounds to 3 significant digits before picking the scale, so a value at the boundary lands in the next unit", () => {
    // 999.6 rounds to 1000, which must show as 1 GW, not 1000 MW.
    expect(formatValue(999.6, "MW")).toBe("1 GW")
    // 999600 rounds to 1000000, which must show as 1 TW, not 1000 GW.
    expect(formatValue(999_600, "MW")).toBe("1 TW")
  })

  it("scales MWh to MWh/GWh/TWh the same way as MW", () => {
    expect(formatValue(950, "MWh")).toBe("950 MWh")
    expect(formatValue(2500, "MWh")).toBe("2.5 GWh")
    expect(formatValue(2_500_000, "MWh")).toBe("2.5 TWh")
  })

  it("formats currency in compact k/M/B notation", () => {
    expect(formatValue(950, "currency")).toBe("950")
    expect(formatValue(12500, "currency")).toBe("12.5k")
    expect(formatValue(3_400_000, "currency")).toBe("3.4M")
    expect(formatValue(2_100_000_000, "currency")).toBe("2.1B")
  })

  it("rounds currency to 3 significant digits before picking the scale too", () => {
    expect(formatValue(999.6, "currency")).toBe("1k")
  })

  it("falls back to formatNumber plus the unit for any other unit", () => {
    expect(formatValue(1234, "count")).toBe("1,234 count")
  })
})
