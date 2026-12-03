import { describe, expect, it } from "vitest"
import type { Schemas } from "@/lib/api/types"
import { seriesGroups, xLabels } from "../compilers/series"
import { tableFixture } from "../compilers/test-fixtures"
import type { ChartPayload, TablePayload } from "../compilers/types"
import { orderPayload } from "./order"

type Row = [string, string, number]

/** A bar table of `rows` as (x, series, value), on the bar fixture's frame. */
function table(rows: Row[], style: Schemas["ChartStyle"], time = false): TablePayload {
  const base = tableFixture("statistics.bar")
  return {
    ...base,
    definition: { ...base.definition, style },
    data: {
      ...base.data,
      columns: ["x", "name", "value"],
      rows,
      encoding: { ...base.data.encoding, x: "x", series: "name", time },
    },
  }
}

function rowsOf(payload: ChartPayload): Row[] {
  if (payload.data.kind !== "table") throw new Error("not a table")
  return payload.data.rows as Row[]
}
/** What the compilers derive from the ordered payload. */
function derived(payload: ChartPayload) {
  if (payload.data.kind !== "table") throw new Error("not a table")
  const frame = { columns: payload.data.columns, rows: payload.data.rows }
  return {
    xs: xLabels(frame, payload.data.encoding),
    series: seriesGroups(frame, payload.data.encoding).map((group) => group.name),
  }
}
const xs = (payload: ChartPayload) => derived(payload).xs
const series = (payload: ChartPayload) => derived(payload).series

const ROWS: Row[] = [
  ["b", "wind", 1],
  ["b", "solar", 1],
  ["a", "wind", 5],
  ["a", "solar", 4],
  ["Other", "wind", 100],
  ["Other", "solar", 100],
  ["c", "wind", 3],
  ["c", "solar", 3],
]

describe("orderPayload", () => {
  it("returns the payload untouched without a style", () => {
    const payload = table(ROWS, {})
    expect(orderPayload(payload)).toBe(payload)
  })

  it("sorts by summed value, largest first, with Other last", () => {
    const out = orderPayload(table(ROWS, { sort: "desc" }))
    expect(xs(out)).toEqual(["a", "c", "b", "Other"])
  })

  it("sorts smallest first, with Other still last", () => {
    const out = orderPayload(table(ROWS, { sort: "asc" }))
    expect(xs(out)).toEqual(["b", "c", "a", "Other"])
  })

  it("orders alphabetically by label, with Other last", () => {
    const out = orderPayload(table(ROWS, { sort: "alpha" }))
    expect(xs(out)).toEqual(["a", "b", "c", "Other"])
  })

  it("leaves a time x alone", () => {
    const payload = table(ROWS, { sort: "desc" }, true)
    expect(rowsOf(orderPayload(payload))).toEqual(ROWS)
  })

  it("moves the listed series first, in the order given", () => {
    const rows: Row[] = [
      ["a", "wind", 1],
      ["a", "solar", 1],
      ["a", "gas", 1],
      ["a", "coal", 1],
    ]
    const out = orderPayload(table(rows, { series_order: ["gas", "wind"] }))
    expect(series(out)).toEqual(["gas", "wind", "solar", "coal"])
  })

  it("keeps the rows themselves and does not mutate the input", () => {
    const payload = table(ROWS, { sort: "desc", series_order: ["solar"] })
    const before = structuredClone(payload)
    const out = orderPayload(payload)
    expect(rowsOf(out)).toEqual(rowsOf(payload))
    expect(payload).toEqual(before)
    expect(series(out)[0]).toBe("solar")
  })

  describe("on a sparse frame", () => {
    const SPARSE: Row[] = [
      ["A", "s1", 1],
      ["B", "s2", 5],
    ]

    it("sort moves x only and leaves the series in frame order", () => {
      const out = orderPayload(table(SPARSE, { sort: "desc" }))
      expect(xs(out)).toEqual(["B", "A"])
      expect(series(out)).toEqual(["s1", "s2"])
    })

    it("series_order moves series only and leaves x in frame order", () => {
      const out = orderPayload(table(SPARSE, { series_order: ["s2"] }))
      expect(series(out)).toEqual(["s2", "s1"])
      expect(xs(out)).toEqual(["A", "B"])
    })

    it("both together set each order independently", () => {
      const out = orderPayload(table(SPARSE, { sort: "desc", series_order: ["s1"] }))
      expect(xs(out)).toEqual(["B", "A"])
      expect(series(out)).toEqual(["s1", "s2"])
      const flipped = orderPayload(table(SPARSE, { sort: "desc", series_order: ["s2"] }))
      expect(xs(flipped)).toEqual(["B", "A"])
      expect(series(flipped)).toEqual(["s2", "s1"])
    })
  })

  it("passes non-table data through", () => {
    const sankey = {
      ...tableFixture("statistics.bar"),
      data: { kind: "sankey" },
    } as unknown as ChartPayload
    expect(orderPayload(sankey)).toBe(sankey)
  })
})
