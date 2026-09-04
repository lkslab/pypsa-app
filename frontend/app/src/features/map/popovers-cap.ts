export const GROUP_CAP = 6

/** `items` truncated to `cap` (default `GROUP_CAP`), with the overflow count. */
export function capped<T>(items: T[], cap: number = GROUP_CAP): { shown: T[]; more: number } {
  if (items.length <= cap) return { shown: items, more: 0 }
  return { shown: items.slice(0, cap), more: items.length - cap }
}
