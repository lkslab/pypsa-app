import { describe, expect, it } from "vitest"
import { axisScale, displayUnit, formatCompact, formatQuantity, formatTickWords, isScalable } from "./format"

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

describe("formatTickWords", () => {
  it("letters large ticks in word steps and leaves small ones plain", () => {
    expect(formatTickWords(20000)).toBe("20k")
    expect(formatTickWords(1.5e6)).toBe("1.5M")
    expect(formatTickWords(2.5e9)).toBe("2.5bn")
    expect(formatTickWords(-40000)).toBe("-40k")
    expect(formatTickWords(500)).toBe("500")
    expect(formatTickWords(0)).toBe("0")
  })
})

describe("formatQuantity", () => {
  it("moves the SI prefix of an energy or power unit with the magnitude", () => {
    expect(formatQuantity(1234, "MWh")).toBe("1.23 GWh")
    expect(formatQuantity(2156758815, "MWh")).toBe("2.16 PWh")
    expect(formatQuantity(620, "GWh")).toBe("620 GWh")
    expect(formatQuantity(0.5, "GW")).toBe("500 MW")
    expect(formatQuantity(3.2e6, "t_co2")).toBe("3.2 Mt CO₂")
    expect(formatQuantity(5e6, "kW")).toBe("5 GW")
  })

  it("steps other units and bare numbers in words", () => {
    expect(formatQuantity(1234567, "EUR")).toBe("1.23 M EUR")
    expect(formatQuantity(2.5e9, "currency")).toBe("2.5 bn currency")
    expect(formatQuantity(2.5e9, "EUR")).toBe("2.5 bn EUR")
    expect(formatQuantity(45.25, "EUR / MWh")).toBe("45.3 EUR / MWh")
    expect(formatQuantity(999, "EUR/MWh")).toBe("999 EUR/MWh")
    expect(formatQuantity(42, null)).toBe("42")
    expect(formatQuantity(0, "MWh")).toBe("0 MWh")
  })
})

describe("displayUnit and isScalable", () => {
  it("letters the record's co2 suffix and leaves other units alone", () => {
    expect(displayUnit("t_co2")).toBe("t CO₂")
    expect(displayUnit("Mt_CO2")).toBe("Mt CO₂")
    expect(displayUnit("MWh_el")).toBe("MWh_el")
    expect(displayUnit("EUR/MWh")).toBe("EUR/MWh")
  })

  it("knows which units a prefix can move", () => {
    expect(isScalable("MWh")).toBe(true)
    expect(isScalable("t_co2")).toBe(true)
    expect(isScalable(" GW ")).toBe(true)
    expect(isScalable("EUR")).toBe(false)
    expect(isScalable("EUR/MWh")).toBe(false)
  })
})

describe("axisScale", () => {
  it("picks one prefix for the axis from its largest magnitude", () => {
    expect(axisScale(1.06e8, "t_co2")).toEqual({ divisor: 1e6, unit: "Mt CO₂" })
    expect(axisScale(2156758815, "MWh")).toEqual({ divisor: 1e9, unit: "PWh" })
    expect(axisScale(0.5, "GW")).toEqual({ divisor: 1e-3, unit: "MW" })
    expect(axisScale(620, "GWh")).toEqual({ divisor: 1, unit: "GWh" })
  })

  it("is the identity for a unit the prefix cannot move, or nothing to show", () => {
    expect(axisScale(1234567, "EUR")).toEqual({ divisor: 1, unit: "EUR" })
    expect(axisScale(0, "MWh")).toEqual({ divisor: 1, unit: "MWh" })
    expect(axisScale(5, "")).toEqual({ divisor: 1, unit: "" })
    expect(axisScale(5, null)).toEqual({ divisor: 1, unit: "" })
  })
})
