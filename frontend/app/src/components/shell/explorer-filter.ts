/**
 * The sidebar explorer's own filter and sort: a case-insensitive substring
 * match, and a pure sorter over the three explorer sort orders.
 */
import type { ExplorerSort } from "@/stores/workspace-layout"

/**
 * Every case-insensitive, non-overlapping occurrence of `query` in `label`, as
 * `[start, end)` ranges in source order. `[]` for a blank query or no match.
 */
export function matchRanges(label: string, query: string): [start: number, end: number][] {
  const needle = query.trim().toLowerCase()
  if (!needle) return []
  const haystack = label.toLowerCase()
  const ranges: [number, number][] = []
  let from = 0
  for (;;) {
    const idx = haystack.indexOf(needle, from)
    if (idx === -1) break
    ranges.push([idx, idx + needle.length])
    from = idx + needle.length
  }
  return ranges
}

export interface SortKeys<T> {
  label: (item: T) => string
  createdAt: (item: T) => string | null | undefined
  modifiedAt?: (item: T) => string | null | undefined
}

/** A missing timestamp sorts last. ISO strings compare lexically, no Date parsing. */
const byTimestampDesc = <T>(items: T[], timeOf: (item: T) => string | null | undefined): T[] =>
  [...items].sort((a, b) => {
    const ta = timeOf(a)
    const tb = timeOf(b)
    if (ta == null && tb == null) return 0
    if (ta == null) return 1
    if (tb == null) return -1
    return tb.localeCompare(ta)
  })

/** Returns a new array, sorted by the given order; `items` is never mutated. */
export function sortItems<T>(items: T[], sort: ExplorerSort, keys: SortKeys<T>): T[] {
  if (sort === "name")
    return [...items].sort((a, b) =>
      keys.label(a).localeCompare(keys.label(b), undefined, { sensitivity: "base", numeric: true }),
    )
  if (sort === "modified")
    return byTimestampDesc(items, (item) => keys.modifiedAt?.(item) ?? keys.createdAt(item))
  return byTimestampDesc(items, keys.createdAt)
}
