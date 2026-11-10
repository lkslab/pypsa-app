/** `tests/fixtures/quantities.json`, the cases pytest reads too: both formatters must agree on every one. */

import { describe, expect, it } from "vitest"
import quantities from "@fixtures/quantities.json"
import { axisScale, displayUnit, formatNumber, formatQuantity, formatShare } from "./format"

interface Fixtures {
  quantities: { value: number | string; unit: string | null; expected: string }[]
  axis: { maxAbs: number; unit: string | null; divisor: number; scaledUnit: string }[]
}
const fixtures = quantities as unknown as Fixtures
const num = (v: number | string) => (typeof v === "string" ? Number(v) : v)

describe("formatQuantity", () => {
  it.each(fixtures.quantities)("$value $unit", ({ value, unit, expected }) => {
    expect(formatQuantity(num(value), unit)).toBe(expected)
    if (!unit) expect(formatNumber(num(value))).toBe(expected)
  })
})

describe("axisScale", () => {
  it.each(fixtures.axis)("$maxAbs $unit", ({ maxAbs, unit, divisor, scaledUnit }) => {
    const scale = axisScale(maxAbs, unit)
    expect(scale.divisor).toBeCloseTo(divisor, 9)
    expect(scale.unit).toBe(scaledUnit)
  })

  it("formats ticks in the scaled unit", () => {
    expect(axisScale(1.06e8, "t_co2").format(4e7)).toBe("40")
  })
})

describe("helpers", () => {
  it("letters CO2", () => expect(displayUnit("t_co2")).toBe("t CO₂"))
  it("prints shares", () => expect(formatShare(12.34)).toBe("(12.3%)"))
})
