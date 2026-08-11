/**
 * Consecutive blocks share a row while their widths fit. The one layout rule,
 * used identically by the reading view and the editor's widgets, so the two
 * views cannot disagree about what sits beside what.
 */
export function packRows<T extends { width?: number | null }>(items: T[]): T[][] {
  const rows: T[][] = []
  let row: T[] = []
  let sum = 0
  for (const item of items) {
    const width = item.width ?? 1
    // Epsilon so three 0.33s survive floating point.
    if (row.length && sum + width > 1 + 1e-9) {
      rows.push(row)
      row = []
      sum = 0
    }
    row.push(item)
    sum += width
  }
  if (row.length) rows.push(row)
  return rows
}
