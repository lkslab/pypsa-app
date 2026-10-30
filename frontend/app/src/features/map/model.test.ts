import { describe, expect, it } from "vitest"
import type { MapGeoResponse, SourceValuesResponse } from "@/lib/api/client"
import {
  aggregate,
  branchValues,
  breakdown,
  busColorValues,
  formatValue,
  glyphCarriers,
  glyphSize,
  type BusTable,
  valuesBranchTable,
  valuesBusTable,
} from "./model"

/** Two locations (A, B) joined by one Line edge, matching bus ids A/B. */
const geo: MapGeoResponse = {
  carrier: "AC",
  carriers: [],
  conversions: {},
  dropped: 0,
  units: {},
  locations: {
    name: ["A", "B"],
    bus: ["A", "B"],
    x: [0, 10],
    y: [0, 0],
    country: [null, null],
    v_nom: [null, null],
  },
  edges: {
    name: ["L_AB"],
    component: ["Line"],
    carrier: [null],
    loc0: ["A"],
    loc1: ["B"],
    x0: [0],
    y0: [0],
    x1: [10],
    y1: [0],
    length: [10],
    geometry: [null],
  },
}

/**
 * Bus A carries a positive wind wedge, a positive solar wedge and a negative
 * H2 value. Bus C has no location row, so its values row is unjoined.
 * Branch L_AB has one value, and there is no row at all for a second,
 * absent edge, covering the no-match branch case separately.
 */
const busValues: SourceValuesResponse = {
  unit: "MW",
  signed: true,
  time_varying: false,
  members: ["A", "A", "A", "C"],
  component: null,
  carrier: ["wind", "solar", "H2", "wind"],
  steps: null,
  values: [[100, 50, -20, 999]],
}

const branchValuesPayload: SourceValuesResponse = {
  unit: "MW",
  signed: false,
  time_varying: false,
  members: ["L_AB"],
  component: ["Line"],
  carrier: null,
  steps: null,
  values: [[7]],
}

/** A bus table over `busValues` with the given value row. */
function busTableOf(row: (number | null)[] = busValues.values[0]!): BusTable {
  return valuesBusTable({ ...busValues, values: [row] }, 0, "AC")
}

describe("valuesBusTable", () => {
  it("joins members, the carrier column and the requested step's row", () => {
    expect(valuesBusTable(busValues, 0, "AC")).toEqual({
      bus: busValues.members,
      carrier: busValues.carrier,
      value: busValues.values[0],
    })
  })

  it("stamps the fallback carrier on every row when the payload has no carrier column", () => {
    const table = valuesBusTable({ ...busValues, carrier: null }, 0, "AC")
    expect(table.carrier).toEqual(["AC", "AC", "AC", "AC"])
  })

  it("reads the row of a time-varying payload at step k", () => {
    const varying: SourceValuesResponse = {
      ...busValues,
      time_varying: true,
      steps: { start: ["a", "b"], weight: [1, 1] },
      values: [[1, 2, 3, 4], [5, 6, 7, 8]],
    }
    expect(valuesBusTable(varying, 1, "AC").value).toEqual([5, 6, 7, 8])
  })
})

describe("valuesBranchTable", () => {
  it("joins the component column, members and the row", () => {
    expect(valuesBranchTable(branchValuesPayload, 0)).toEqual({
      component: ["Line"],
      name: ["L_AB"],
      value: [7],
    })
  })

  it("throws for a null component, a bus payload on a branch channel being a contract violation", () => {
    expect(() => valuesBranchTable(busValues, 0)).toThrow()
  })
})

describe("glyphSize", () => {
  it("is the larger of total and negTotal", () => {
    const base = { index: 0, location: "A", bus: "A", x: 0, y: 0, wedges: [], negWedges: [] }
    expect(glyphSize({ ...base, total: 150, negTotal: 20 })).toBe(150)
    expect(glyphSize({ ...base, total: 10, negTotal: 20 })).toBe(20)
  })
})

describe("branchValues", () => {
  const table = valuesBranchTable(branchValuesPayload, 0)

  it("aligns with geo.edges and gives an unmatched edge null", () => {
    const geoWithExtraEdge: MapGeoResponse = {
      ...geo,
      edges: {
        ...geo.edges,
        name: ["L_AB", "L_GHOST"],
        component: ["Line", "Line"],
        carrier: [null, null],
        loc0: ["A", "A"],
        loc1: ["B", "B"],
        x0: [0, 0],
        y0: [0, 0],
        x1: [10, 10],
        y1: [0, 0],
        length: [10, 10],
        geometry: [null, null],
      },
    }
    expect(branchValues(geoWithExtraEdge, table)).toEqual([7, null])
  })

  it("resolves to all-null when table is undefined", () => {
    expect(branchValues(geo, undefined)).toEqual([null])
  })
})

describe("busColorValues", () => {
  const table = busTableOf()

  it("sums the signed value of every row for a bus, aligned with geo.locations, null for a bus with no row", () => {
    // A: 100 (wind) + 50 (solar) - 20 (H2) = 130. B has no row at all -> null. C's row never reaches a location.
    expect(busColorValues(geo, table)).toEqual([130, null])
  })

  it("treats a null cell as 0 but still counts the bus as having a row", () => {
    const nulled = busTableOf([null, 50, -20, 999])
    expect(busColorValues(geo, nulled)).toEqual([30, null])
  })

  it("resolves to all-null when table is undefined", () => {
    expect(busColorValues(geo, undefined)).toEqual([null, null])
  })
})

describe("glyphCarriers", () => {
  it("lists distinct carriers with a nonzero value, payload order, including a carrier that is only negative", () => {
    const table = busTableOf()
    expect(glyphCarriers(table)).toEqual(["wind", "solar", "H2"])
  })

  it("resolves to empty when table is undefined", () => {
    expect(glyphCarriers(undefined)).toEqual([])
  })
})

describe("breakdown", () => {
  const table = busTableOf()

  it("keeps negative values signed and sorts by |value| descending", () => {
    expect(breakdown(table, "A")).toEqual([
      { carrier: "wind", value: 100 },
      { carrier: "solar", value: 50 },
      { carrier: "H2", value: -20 },
    ])
  })

  it("does not remove a hidden carrier (breakdown has no hidden-carrier concept)", () => {
    // breakdown takes no hiddenCarriers argument, so the H2 row above stays regardless.
    const rows = breakdown(table, "A")
    expect(rows.some((r) => r.carrier === "H2")).toBe(true)
  })
})

describe("aggregate", () => {
  it("sums per carrier across the given buses and counts them", () => {
    const other = valuesBusTable(
      { ...busValues, members: ["A", "A", "B"], carrier: ["wind", "solar", "wind"], values: [[100, 50, 30]] },
      0,
      "AC",
    )
    const result = aggregate(other, ["A", "B"])
    expect(result.count).toBe(2)
    expect(result.rows).toEqual(
      expect.arrayContaining([
        { carrier: "wind", value: 130 },
        { carrier: "solar", value: 50 },
      ]),
    )
  })
})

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
