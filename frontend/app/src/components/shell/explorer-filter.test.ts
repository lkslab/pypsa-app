import { describe, expect, it } from "vitest"
import { matchRanges } from "./explorer-filter"

describe("matchRanges", () => {
  it("is case-insensitive", () => {
    expect(matchRanges("Base Case", "case")).toEqual([[5, 9]])
    expect(matchRanges("Base Case", "BASE")).toEqual([[0, 4]])
  })

  it("returns every non-overlapping occurrence", () => {
    expect(matchRanges("ababab", "ab")).toEqual([
      [0, 2],
      [2, 4],
      [4, 6],
    ])
  })

  it("returns [] for an empty query", () => {
    expect(matchRanges("Base Case", "")).toEqual([])
    expect(matchRanges("Base Case", "   ")).toEqual([])
  })

  it("returns [] when there is no match", () => {
    expect(matchRanges("Base Case", "zzz")).toEqual([])
  })

  it("returns [] for an empty label", () => {
    expect(matchRanges("", "lv1")).toEqual([])
  })
})
