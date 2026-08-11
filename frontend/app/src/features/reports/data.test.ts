import { describe, expect, it } from "vitest"
import { aggregate, normalizeStat } from "./data"
import type { TightFrame } from "./stat-batcher"

const frame = (partial: Partial<TightFrame>): TightFrame => ({
  index: [],
  columns: [],
  data: [],
  columns_kind: "category",
  ...partial,
})

describe("normalizeStat", () => {
  it("reads a one-column frame (a Series) as one categorical series", () => {
    const out = normalizeStat(
      frame({
        index: [["coal"], ["wind"], ["solar"]],
        columns: [["value"]],
        data: [[1], [2], [null]],
      }),
    )

    expect(out.kind).toBe("categorical")
    expect(out.categories).toEqual(["coal", "wind", "solar"])
    expect(out.series).toEqual([{ name: "value", carrier: "value", values: [1, 2, null] }])
  })

  it("joins MultiIndex levels and keeps the last one as the carrier", () => {
    const out = normalizeStat(
      frame({
        index: [
          ["Generator", "coal"],
          ["Link", "H2"],
        ],
        columns: [["value"]],
        data: [[1], [2]],
      }),
    )

    expect(out.categories).toEqual(["Generator · coal", "Link · H2"])
    // What a single-series bar chart colours each bar by.
    expect(out.categoryCarriers).toEqual(["coal", "H2"])
  })

  it("reads a multi-column frame as one series per column", () => {
    const out = normalizeStat(
      frame({
        index: [["coal"], ["wind"]],
        columns: [["net-a"], ["net-b"]],
        data: [
          [1, 2],
          [3, 4],
        ],
      }),
    )

    expect(out.series).toEqual([
      { name: "net-a", carrier: "net-a", values: [1, 3] },
      { name: "net-b", carrier: "net-b", values: [2, 4] },
    ])
  })

  it("trusts columns_kind rather than sniffing the labels", () => {
    const out = normalizeStat(
      frame({
        index: [["Generator", "coal"]],
        columns: [["2030-01-01T00:00:00"], ["2030-01-01T01:00:00"]],
        data: [[5, 6]],
        columns_kind: "datetime",
      }),
    )

    expect(out.kind).toBe("timeseries")
    expect(out.categories).toEqual(["2030-01-01T00:00:00", "2030-01-01T01:00:00"])
    expect(out.series).toEqual([{ name: "Generator · coal", carrier: "coal", values: [5, 6] }])
  })

  it("keeps a date-shaped category label categorical", () => {
    const out = normalizeStat(
      frame({
        index: [["2030-01-01"]],
        columns: [["value"]],
        data: [[7]],
      }),
    )

    expect(out.kind).toBe("categorical")
  })

  it("survives an empty result", () => {
    const out = normalizeStat(frame({ columns: [["value"]] }))

    expect(out.categories).toEqual([])
    expect(out.series).toEqual([{ name: "value", carrier: "value", values: [] }])
  })
})

describe("aggregate", () => {
  const stat = normalizeStat(
    frame({
      index: [["coal"], ["wind"], ["solar"]],
      columns: [["value"]],
      data: [[2], [4], [null]],
    }),
  )

  it("sums, ignoring the holes", () => {
    expect(aggregate(stat, "sum")).toBe(6)
  })

  it("means over the present values only", () => {
    expect(aggregate(stat, "mean")).toBe(3)
  })

  it("takes extremes", () => {
    expect(aggregate(stat, "max")).toBe(4)
    expect(aggregate(stat, "min")).toBe(2)
  })

  it("has nothing to report when every value is missing", () => {
    const empty = normalizeStat(frame({ index: [["coal"]], columns: [["value"]], data: [[null]] }))
    expect(aggregate(empty, "sum")).toBeNull()
  })
})
