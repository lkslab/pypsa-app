import { describe, expect, it } from "vitest"
import type { MapGeoResponse, SourceValuesResponse } from "@/lib/api/types"
import type { MapData } from "../data/use-data"
import { type BusTable, valuesBranchTable, valuesBusTable } from "../data/tables"
import { aggregate, breakdown, buildGlyphs, glyphSize } from "./glyphs"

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

/** Every channel off except the ones given. */
function dataOf(tables: Partial<MapData> = {}): MapData {
  return {
    busTable: undefined,
    busColorTable: undefined,
    branchTable: undefined,
    branchColorTable: undefined,
    flowTable: undefined,
    error: undefined,
    ...tables,
  }
}

const NONE_HIDDEN: ReadonlySet<string> = new Set()
const GROUPED = { grouped: true, splitActive: false }

describe("buildGlyphs", () => {
  it("keys each bus on its location name at the location's position, in payload order", () => {
    const { buses } = buildGlyphs(geo, dataOf(), GROUPED, NONE_HIDDEN)
    expect(buses.map((b) => [b.id, b.index, b.bus, b.position])).toEqual([
      ["A", 0, "A", [0, 0]],
      ["B", 1, "B", [10, 0]],
    ])
  })

  it("folds a negative value into the positive half when not split, one wedge per carrier when grouped", () => {
    const { buses } = buildGlyphs(geo, dataOf({ busTable: busTableOf() }), GROUPED, NONE_HIDDEN)
    const [a, b] = buses
    expect(a!.wedges).toEqual([
      { carrier: "wind", value: 100 },
      { carrier: "solar", value: 50 },
      { carrier: "H2", value: 20 },
    ])
    expect(a!.total).toBe(170)
    expect(a!.negWedges).toEqual([])
    expect(a!.negTotal).toBe(0)
    // B has no row at all; C's row has no location and lands nowhere.
    expect(b!.wedges).toEqual([])
    expect(b!.total).toBe(0)
  })

  it("drops a hidden carrier from the wedges and the total", () => {
    const { buses } = buildGlyphs(
      geo,
      dataOf({ busTable: busTableOf() }),
      GROUPED,
      new Set(["solar"]),
    )
    expect(buses[0]!.wedges).toEqual([
      { carrier: "wind", value: 100 },
      { carrier: "H2", value: 20 },
    ])
    expect(buses[0]!.total).toBe(120)
  })

  it("collapses every row of a bus into one unnamed wedge when not grouped", () => {
    const { buses } = buildGlyphs(
      geo,
      dataOf({ busTable: busTableOf() }),
      { grouped: false, splitActive: false },
      NONE_HIDDEN,
    )
    expect(buses[0]!.wedges).toEqual([{ carrier: "", value: 170 }])
    expect(buses[0]!.total).toBe(170)
  })

  it("puts a negative value in the lower half, as its magnitude, when split is active", () => {
    const { buses } = buildGlyphs(
      geo,
      dataOf({ busTable: busTableOf() }),
      { grouped: true, splitActive: true },
      NONE_HIDDEN,
    )
    expect(buses[0]!.wedges).toEqual([
      { carrier: "wind", value: 100 },
      { carrier: "solar", value: 50 },
    ])
    expect(buses[0]!.total).toBe(150)
    expect(buses[0]!.negWedges).toEqual([{ carrier: "H2", value: 20 }])
    expect(buses[0]!.negTotal).toBe(20)
  })

  it("lists the carriers with any value, hidden or not", () => {
    const { carriers } = buildGlyphs(
      geo,
      dataOf({ busTable: busTableOf() }),
      GROUPED,
      new Set(["solar"]),
    )
    expect(carriers).toEqual(["wind", "solar", "H2"])
  })

  it("leaves every value column null while its channel has no table", () => {
    const glyphs = buildGlyphs(geo, dataOf(), GROUPED, NONE_HIDDEN)
    expect(glyphs.branchValues).toBeNull()
    expect(glyphs.flowValues).toBeNull()
    expect(glyphs.busColorValues).toBeNull()
    expect(glyphs.branchColorValues).toBeNull()
  })

  it("aligns each value column with the edges or locations it joins", () => {
    const branch = valuesBranchTable(branchValuesPayload, 0)
    const flow = valuesBranchTable({ ...branchValuesPayload, values: [[-3]] }, 0)
    const glyphs = buildGlyphs(
      geo,
      dataOf({
        branchTable: branch,
        flowTable: flow,
        branchColorTable: branch,
        busColorTable: busTableOf(),
      }),
      GROUPED,
      NONE_HIDDEN,
    )
    expect(glyphs.branchValues).toEqual([7])
    expect(glyphs.flowValues).toEqual([-3])
    expect(glyphs.branchColorValues).toEqual([7])
    // A: 100 (wind) + 50 (solar) - 20 (H2) = 130. B has no row at all -> null. C's row never reaches a location.
    expect(glyphs.busColorValues).toEqual([130, null])
  })

  it("gives an edge with no row in the branch table a null value", () => {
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
    const branch = valuesBranchTable(branchValuesPayload, 0)
    const glyphs = buildGlyphs(
      geoWithExtraEdge,
      dataOf({ branchTable: branch }),
      GROUPED,
      NONE_HIDDEN,
    )
    expect(glyphs.branchValues).toEqual([7, null])
  })

  it("colours a bus by its signed sum, a null cell counting as 0 but still as a row, hidden carriers included", () => {
    const nulled = busTableOf([null, 50, -20, 999])
    const glyphs = buildGlyphs(geo, dataOf({ busColorTable: nulled }), GROUPED, new Set(["solar"]))
    expect(glyphs.busColorValues).toEqual([30, null])
  })
})

describe("glyphSize", () => {
  it("is the larger of total and negTotal", () => {
    const base = {
      id: "A",
      index: 0,
      location: "A",
      bus: "A",
      position: [0, 0] as const,
      wedges: [],
      negWedges: [],
    }
    expect(glyphSize({ ...base, total: 150, negTotal: 20 })).toBe(150)
    expect(glyphSize({ ...base, total: 10, negTotal: 20 })).toBe(20)
  })
})

describe("buildGlyphs carriers", () => {
  it("lists distinct carriers with a nonzero value, payload order, including a carrier that is only negative", () => {
    const { carriers } = buildGlyphs(geo, dataOf({ busTable: busTableOf() }), GROUPED, NONE_HIDDEN)
    expect(carriers).toEqual(["wind", "solar", "H2"])
  })

  it("resolves to empty without a bus table", () => {
    expect(buildGlyphs(geo, dataOf(), GROUPED, NONE_HIDDEN).carriers).toEqual([])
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
      {
        ...busValues,
        members: ["A", "A", "B"],
        carrier: ["wind", "solar", "wind"],
        values: [[100, 50, 30]],
      },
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
