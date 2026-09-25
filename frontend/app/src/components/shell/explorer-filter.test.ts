import { describe, expect, it } from "vitest"
import { matchRanges, sortItems, type SortKeys } from "./explorer-filter"

interface Item {
  label: string
  createdAt: string | null
  modifiedAt?: string | null
}

const keys: SortKeys<Item> = {
  label: (item) => item.label,
  createdAt: (item) => item.createdAt,
  modifiedAt: (item) => item.modifiedAt,
}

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

describe("sortItems", () => {
  it("sorts by label case-insensitively and numeric-aware for name", () => {
    const items: Item[] = [
      { label: "base_s_128", createdAt: "2024-01-01T00:00:00Z" },
      { label: "base_s_39", createdAt: "2024-01-02T00:00:00Z" },
      { label: "Base_s_2", createdAt: "2024-01-03T00:00:00Z" },
    ]
    expect(sortItems(items, "name", keys).map((i) => i.label)).toEqual([
      "Base_s_2",
      "base_s_39",
      "base_s_128",
    ])
  })

  it("orders newest by createdAt descending, null last", () => {
    const items: Item[] = [
      { label: "a", createdAt: "2024-01-01T00:00:00Z" },
      { label: "b", createdAt: null },
      { label: "c", createdAt: "2024-02-01T00:00:00Z" },
    ]
    expect(sortItems(items, "newest", keys).map((i) => i.label)).toEqual(["c", "a", "b"])
  })

  it("modified prefers modifiedAt, falls back to createdAt when the accessor is absent", () => {
    const items: Item[] = [
      { label: "a", createdAt: "2024-01-01T00:00:00Z", modifiedAt: "2024-05-01T00:00:00Z" },
      { label: "b", createdAt: "2024-03-01T00:00:00Z", modifiedAt: null },
    ]
    expect(sortItems(items, "modified", keys).map((i) => i.label)).toEqual(["a", "b"])

    const noModifiedAccessor: SortKeys<Item> = { label: keys.label, createdAt: keys.createdAt }
    expect(sortItems(items, "modified", noModifiedAccessor).map((i) => i.label)).toEqual(["b", "a"])
  })

  it("does not mutate the input array", () => {
    const items: Item[] = [
      { label: "b", createdAt: "2024-01-01T00:00:00Z" },
      { label: "a", createdAt: "2024-01-02T00:00:00Z" },
    ]
    const original = [...items]
    sortItems(items, "name", keys)
    expect(items).toEqual(original)
  })
})
