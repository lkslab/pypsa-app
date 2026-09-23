/**
 * The sidebar explorer's own filter: a case-insensitive substring match plus
 * the row cap it replaces when a query is typed.
 */

/** Rows a category shows without a query, before its "Show all" link. */
export const EXPLORER_CAP = 4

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
