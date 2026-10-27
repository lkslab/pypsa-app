import { describe, expect, it } from "vitest"
import { CARRIER_NAME_EXAMPLES, displayCarrier } from "./carrier-names"

describe("displayCarrier", () => {
  // the table's own examples, which the backend's twin runs too (tests/charts/test_display_names.py)
  it.each(CARRIER_NAME_EXAMPLES)("letters %s (%s) as %s", (name, dimension, shown) => {
    expect(displayCarrier(name, dimension)).toBe(shown)
  })

  it("rewrites whole words only", () => {
    expect(displayCarrier("suburban centrality")).toBe("Suburban centrality")
    expect(displayCarrier("co2x")).toBe("Co2x")
  })

  it("rewrites every occurrence and keeps the rest of the name as it is", () => {
    expect(displayCarrier("urban central heat to urban central heat")).toBe("District heat to district heat")
    expect(displayCarrier("H2 for urban central CHP")).toBe("H2 for district CHP")
  })
})
