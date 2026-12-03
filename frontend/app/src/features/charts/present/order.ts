/** The x and series orders the `sort` and `series_order` knobs ask for. */
import type { ChartPayload, Encoding } from "../compilers/types"
import { columnIndex, label, finite, VALUE, type Row } from "../compilers/series"

/** The x category a fold leaves its remainder in, kept last whatever the sort. */
const OTHER = "Other"

/** Each x label's place in the requested order. */
function xRanks(
  rows: Row[],
  xColumn: number,
  valueColumn: number,
  sort: "asc" | "desc" | "alpha",
): Map<string, number> {
  const totals = new Map<string, number>()
  for (const row of rows) {
    const x = label(row[xColumn])
    totals.set(x, (totals.get(x) ?? 0) + (finite(row[valueColumn]) ?? 0))
  }
  const labels = [...totals.keys()]
  const byValue = (a: string, b: string) =>
    sort === "asc" ? totals.get(a)! - totals.get(b)! : totals.get(b)! - totals.get(a)!
  const compare = sort === "alpha" ? (a: string, b: string) => a.localeCompare(b) : byValue
  const ordered = [
    ...labels.filter((x) => x !== OTHER).sort(compare),
    ...labels.filter((x) => x === OTHER),
  ]
  return new Map(ordered.map((x, i) => [x, i]))
}

/** The payload with the requested orders recorded on its encoding, rows untouched. */
export function orderPayload(payload: ChartPayload): ChartPayload {
  const { data } = payload
  const style = payload.definition.style
  if (data.kind !== "table" || !style) return payload
  const enc = data.encoding
  const sort = enc.x && !enc.time ? style.sort : null
  const seriesOrder = enc.series ? (style.series_order ?? []) : []
  if (!sort && seriesOrder.length === 0) return payload

  const encoding: Encoding = { ...enc }
  if (sort && enc.x) {
    const frame = { columns: data.columns, rows: data.rows }
    const ranks = xRanks(data.rows, columnIndex(frame, enc.x), columnIndex(frame, VALUE), sort)
    encoding.x_order = [...ranks.keys()]
  }
  if (seriesOrder.length > 0) encoding.series_order = [...seriesOrder]
  return { ...payload, data: { ...data, encoding } }
}
