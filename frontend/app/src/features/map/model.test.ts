import { describe, expect, it } from "vitest"
import type { MapGeoResponse, MapMetricsResponse } from "@/lib/api/client"
import {
  aggregate,
  branchValues,
  breakdown,
  busColorValues,
  busGlyphs,
  formatValue,
  glyphCarriers,
  glyphSize,
  metricsBranchTable,
  metricsBusTable,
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
    capacity: [5],
    length: [10],
    geometry: [null],
  },
}

/**
 * Bus A carries a positive wind wedge, a positive solar wedge and a negative
 * H2 value. Bus C has no location row, so its metrics row is unjoined.
 * Branch L_AB has an optimal_capacity row, and there is no row at all for a
 * second, absent edge, covering the no-match branch case separately.
 */
const metrics: MapMetricsResponse = {
  carrier: null,
  has_results: true,
  transmission_carriers: [],
  units: {
    installed_capacity: "MW",
    optimal_capacity: "MW",
    expanded_capacity: "MW",
    capex: "currency",
    nominal_capacity: "MW",
  },
  buses: {
    bus: ["A", "A", "A", "C"],
    carrier: ["wind", "solar", "H2", "wind"],
    installed_capacity: [100, 50, -20, 999],
    optimal_capacity: [100, 50, -20, 999],
    expanded_capacity: [10, 5, -2, 99],
    capex: null,
  },
  branches: {
    component: ["Line"],
    name: ["L_AB"],
    carrier: [null],
    nominal_capacity: [5],
    optimal_capacity: [7],
    expanded_capacity: null,
  },
}

describe("metricsBusTable", () => {
  it("joins the bus/carrier columns with the requested metric's values", () => {
    const table = metricsBusTable(metrics, "optimal_capacity")
    expect(table).toEqual({
      bus: metrics.buses.bus,
      carrier: metrics.buses.carrier,
      value: metrics.buses.optimal_capacity,
    })
  })

  it("throws for a missing column instead of silently drawing all-dot glyphs (a contract violation, not the unsolved case, which resolveMetrics substitutes away before this is ever called)", () => {
    const missingColumn: MapMetricsResponse = { ...metrics, buses: { ...metrics.buses, capex: null } }
    expect(() => metricsBusTable(missingColumn, "capex")).toThrow()
  })

  it("throws for a name absent from the payload and for an id column, never returning an id column as values", () => {
    expect(() => metricsBusTable(metrics, "no_such_metric")).toThrow()
    expect(() => metricsBusTable(metrics, "carrier")).toThrow()
  })
})

describe("metricsBranchTable", () => {
  it("joins the component/name columns with the requested metric's values", () => {
    const table = metricsBranchTable(metrics, "optimal_capacity")
    expect(table).toEqual({
      component: metrics.branches.component,
      name: metrics.branches.name,
      value: metrics.branches.optimal_capacity,
    })
  })

  it("throws for a missing column instead of silently returning all-null", () => {
    const missingColumn: MapMetricsResponse = { ...metrics, branches: { ...metrics.branches, expanded_capacity: null } }
    expect(() => metricsBranchTable(missingColumn, "expanded_capacity")).toThrow()
  })

  it("throws for a name absent from the payload and for an id column, never returning an id column as values", () => {
    expect(() => metricsBranchTable(metrics, "no_such_metric")).toThrow()
    expect(() => metricsBranchTable(metrics, "component")).toThrow()
  })
})

describe("busGlyphs", () => {
  const table = metricsBusTable(metrics, "optimal_capacity")

  it("returns one glyph per geo location, in payload order", () => {
    const glyphs = busGlyphs(geo, table, new Set(), { split: false, grouped: true })
    expect(glyphs.map((g) => g.location)).toEqual(["A", "B"])
  })

  it("drops a metrics bus with no matching location row", () => {
    const glyphs = busGlyphs(geo, table, new Set(), { split: false, grouped: true })
    // Bus C's row (wind, 999) never reaches A or B, and no glyph is created for it.
    const busA = glyphs.find((g) => g.bus === "A")
    expect(busA?.wedges.some((w) => w.value === 999)).toBe(false)
    expect(glyphs.some((g) => g.bus === "C")).toBe(false)
  })

  it("joins a negative row into wedges by its absolute value when unsplit, never dropping it", () => {
    const glyphs = busGlyphs(geo, table, new Set(), { split: false, grouped: true })
    const busA = glyphs.find((g) => g.bus === "A")
    expect(busA?.wedges).toEqual([
      { carrier: "wind", value: 100 },
      { carrier: "solar", value: 50 },
      { carrier: "H2", value: 20 }, // -20 joins as |value|, per the never-drop rule
    ])
    expect(busA?.total).toBe(170)
    expect(busA?.negTotal).toBe(0)
    expect(busA?.negWedges).toEqual([])
  })

  it("puts a negative row in negWedges with its absolute value when split", () => {
    const glyphs = busGlyphs(geo, table, new Set(), { split: true, grouped: true })
    const busA = glyphs.find((g) => g.bus === "A")
    expect(busA?.wedges).toEqual([
      { carrier: "wind", value: 100 },
      { carrier: "solar", value: 50 },
    ])
    expect(busA?.negWedges).toEqual([{ carrier: "H2", value: 20 }])
    expect(busA?.negTotal).toBe(20)
  })

  it("drops a hidden carrier from both halves when split", () => {
    const glyphs = busGlyphs(geo, table, new Set(["solar", "H2"]), { split: true, grouped: true })
    const busA = glyphs.find((g) => g.bus === "A")
    expect(busA?.wedges).toEqual([{ carrier: "wind", value: 100 }])
    expect(busA?.total).toBe(100)
    expect(busA?.negWedges).toEqual([])
    expect(busA?.negTotal).toBe(0)
  })

  it("drops a hidden carrier from wedges and the total when unsplit", () => {
    const glyphs = busGlyphs(geo, table, new Set(["solar", "H2"]), { split: false, grouped: true })
    const busA = glyphs.find((g) => g.bus === "A")
    expect(busA?.wedges).toEqual([{ carrier: "wind", value: 100 }])
    expect(busA?.total).toBe(100)
  })

  it("treats a null cell as 0", () => {
    const nulled = metricsBusTable(
      { ...metrics, buses: { ...metrics.buses, optimal_capacity: [null, 50, -20, 999] } },
      "optimal_capacity",
    )
    const glyphs = busGlyphs(geo, nulled, new Set(), { split: true, grouped: true })
    const busA = glyphs.find((g) => g.bus === "A")
    expect(busA?.wedges).toEqual([{ carrier: "solar", value: 50 }])
  })

  it("resolves to empty glyphs when table is undefined", () => {
    const glyphs = busGlyphs(geo, undefined, new Set(), { split: false, grouped: true })
    expect(glyphs).toEqual([
      { index: 0, location: "A", bus: "A", x: 0, y: 0, total: 0, wedges: [], negTotal: 0, negWedges: [] },
      { index: 1, location: "B", bus: "B", x: 10, y: 0, total: 0, wedges: [], negTotal: 0, negWedges: [] },
    ])
  })

  it("collapses two carriers into one totalling wedge when grouped is false", () => {
    const glyphs = busGlyphs(geo, table, new Set(), { split: true, grouped: false })
    const busA = glyphs.find((g) => g.bus === "A")
    // positives 100 (wind) + 50 (solar) collapse into a single "" wedge
    expect(busA?.wedges).toEqual([{ carrier: "", value: 150 }])
    expect(busA?.total).toBe(150)
  })

  it("collapses negatives into a single negWedge when grouped is false and split", () => {
    const glyphs = busGlyphs(geo, table, new Set(), { split: true, grouped: false })
    const busA = glyphs.find((g) => g.bus === "A")
    expect(busA?.negWedges).toEqual([{ carrier: "", value: 20 }])
    expect(busA?.negTotal).toBe(20)
  })

  it("folds the collapsed negative into the single positive wedge when grouped is false and unsplit", () => {
    const glyphs = busGlyphs(geo, table, new Set(), { split: false, grouped: false })
    const busA = glyphs.find((g) => g.bus === "A")
    expect(busA?.wedges).toEqual([{ carrier: "", value: 170 }]) // 100 + 50 + |-20|
    expect(busA?.total).toBe(170)
    expect(busA?.negWedges).toEqual([])
    expect(busA?.negTotal).toBe(0)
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
  const table = metricsBranchTable(metrics, "optimal_capacity")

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
        capacity: [5, null],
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
  const table = metricsBusTable(metrics, "optimal_capacity")

  it("sums the signed value of every row for a bus, aligned with geo.locations, null for a bus with no row", () => {
    // A: 100 (wind) + 50 (solar) - 20 (H2) = 130; B has no row at all -> null; C's row never reaches a location.
    expect(busColorValues(geo, table)).toEqual([130, null])
  })

  it("treats a null cell as 0 but still counts the bus as having a row", () => {
    const nulled = metricsBusTable(
      { ...metrics, buses: { ...metrics.buses, optimal_capacity: [null, 50, -20, 999] } },
      "optimal_capacity",
    )
    expect(busColorValues(geo, nulled)).toEqual([30, null])
  })

  it("resolves to all-null when table is undefined", () => {
    expect(busColorValues(geo, undefined)).toEqual([null, null])
  })
})

describe("glyphCarriers", () => {
  it("lists distinct carriers with a nonzero value, payload order, including a carrier that is only negative", () => {
    const table = metricsBusTable(metrics, "optimal_capacity")
    expect(glyphCarriers(table)).toEqual(["wind", "solar", "H2"])
  })

  it("resolves to empty when table is undefined", () => {
    expect(glyphCarriers(undefined)).toEqual([])
  })
})

describe("breakdown", () => {
  const table = metricsBusTable(metrics, "optimal_capacity")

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
    const other = metricsBusTable(
      {
        ...metrics,
        buses: {
          bus: ["A", "A", "B"],
          carrier: ["wind", "solar", "wind"],
          installed_capacity: [100, 50, 30],
          optimal_capacity: [100, 50, 30],
          expanded_capacity: [10, 5, 3],
          capex: null,
        },
      },
      "optimal_capacity",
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

describe("valuesBusTable", () => {
  it("aligns bus/carrier/value by index, stamping every row with the resolved carrier", () => {
    const table = valuesBusTable(["A", "B", "C"], [1, null, 3], "AC")
    expect(table).toEqual({
      bus: ["A", "B", "C"],
      carrier: ["AC", "AC", "AC"],
      value: [1, null, 3],
    })
  })
})

describe("valuesBranchTable", () => {
  it("aligns component/name/value by index, stamping every row with the given component", () => {
    const table = valuesBranchTable("Line", ["L1", "L2"], [5, null])
    expect(table).toEqual({
      component: ["Line", "Line"],
      name: ["L1", "L2"],
      value: [5, null],
    })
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
