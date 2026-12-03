/** Table to series plumbing shared by the cartesian compilers: x labels, series groups, alignment and pairs over a frame in row order. */
import type { Encoding, TableData } from "./types"

export type { Encoding, TableData }

export type Row = TableData["rows"][number]
export type Cell = Row[number]

/** Rows with their column names; a part of a table keeps the whole table's columns. */
export interface Frame {
  columns: string[]
  rows: Row[]
}

/** The series or x of a chart split on nothing. */
export const TOTAL = "total"
export const VALUE = "value"

export function columnIndex(frame: Frame, name: string): number {
  const index = frame.columns.indexOf(name)
  if (index < 0) throw new Error(`the table has no column "${name}"`)
  return index
}

/** A category or series label: the raw id (timestamps are already ISO strings). */
export const label = (cell: Cell): string => (cell == null ? "" : String(cell))

/** A drawable number: missing and non-finite cells are null. */
export const finite = (cell: Cell): number | null =>
  typeof cell === "number" && Number.isFinite(cell) ? cell : null

/** The distinct labels of `column` in first-seen order. */
export function distinct(frame: Frame, column: string): string[] {
  const index = columnIndex(frame, column)
  return [...new Set(frame.rows.map((row) => label(row[index])))]
}

/** `frame` split on `column` into one part per label, in first-seen order. */
export function partition(frame: Frame, column: string): { name: string; frame: Frame }[] {
  const index = columnIndex(frame, column)
  const parts = new Map<string, Row[]>()
  for (const row of frame.rows) {
    const key = label(row[index])
    const rows = parts.get(key)
    if (rows) rows.push(row)
    else parts.set(key, [row])
  }
  return [...parts].map(([name, rows]) => ({ name, frame: { columns: frame.columns, rows } }))
}

/** `names` with those in `order` first, in the order given; the rest keep their place. */
export function ordered(names: string[], order?: string[]): string[] {
  if (!order) return names
  const rank = new Map(order.map((name, i) => [name, i]))
  const at = (name: string) => rank.get(name) ?? order.length
  return [...names].sort((a, b) => at(a) - at(b))
}

/** The distinct x values in first-seen order, or `enc.x_order`. */
export function xLabels(frame: Frame, enc: Encoding): string[] {
  return enc.x ? ordered(distinct(frame, enc.x), enc.x_order) : [TOTAL]
}

/** The frame split into one piece per series value, in first-seen or `enc.series_order` order. */
export function seriesGroups(frame: Frame, enc: Encoding): { name: string; frame: Frame }[] {
  if (!enc.series) return [{ name: TOTAL, frame }]
  const parts = partition(frame, enc.series)
  const names = ordered(
    parts.map((part) => part.name),
    enc.series_order,
  )
  return names.map((name) => parts.find((part) => part.name === name)!)
}

/** The dimension of what x carries, `total` without an x column. */
export const xDimension = (enc: Encoding): string => enc.x ?? TOTAL

/** The dimension of what splits the series, `total` without a series column. */
export const seriesDimension = (enc: Encoding): string => enc.series ?? TOTAL

/** `part`'s values on `categories`, null where it has none; the last row of a category wins. */
export function align(part: Frame, enc: Encoding, categories: string[]): (number | null)[] {
  const values = columnIndex(part, VALUE)
  if (!enc.x) return [part.rows.length ? finite(part.rows[0][values]) : null]
  const x = columnIndex(part, enc.x)
  const byX = new Map<string, number | null>()
  for (const row of part.rows) byX.set(label(row[x]), finite(row[values]))
  return categories.map((category) => byX.get(category) ?? null)
}

/** `part` as `[x, value]` pairs in row order. */
export function pairs(part: Frame, enc: Encoding): [string, number | null][] {
  if (!enc.x) throw new Error("pairs need an x column")
  const x = columnIndex(part, enc.x)
  const values = columnIndex(part, VALUE)
  return part.rows.map((row) => [label(row[x]), finite(row[values])])
}

/** `part`'s finite values in row order. */
export function finiteValues(part: Frame): number[] {
  const values = columnIndex(part, VALUE)
  return part.rows
    .map((row) => finite(row[values]))
    .filter((value): value is number => value !== null)
}

/** The facet values in first-seen order, those in `order` first. */
export function panelValues(frame: Frame, facet: string, order?: string[]): string[] {
  const seen = distinct(frame, facet)
  if (!order) return seen
  const wanted = [...new Set(order)].filter((value) => seen.includes(value))
  return [...wanted, ...seen.filter((value) => !wanted.includes(value))]
}

/** The largest |value| of `frame`, or 0 without a finite value. */
export function maxMagnitude(frame: Frame): number {
  return finiteValues(frame).reduce((max, value) => Math.max(max, Math.abs(value)), 0)
}

/** The largest per-x stack of each sign as magnitudes, 0 without one. */
export function stackExtent(frame: Frame, enc: Encoding): { up: number; down: number } {
  const x = enc.x ? columnIndex(frame, enc.x) : -1
  const values = columnIndex(frame, VALUE)
  const up = new Map<string, number>()
  const down = new Map<string, number>()
  for (const row of frame.rows) {
    const value = finite(row[values])
    if (value === null) continue
    const sums = value < 0 ? down : up
    const key = x < 0 ? TOTAL : label(row[x])
    sums.set(key, (sums.get(key) ?? 0) + Math.abs(value))
  }
  return { up: Math.max(0, ...up.values()), down: Math.max(0, ...down.values()) }
}

/** The largest per-x stack of either sign, or 0 without a finite value. */
export function stackMagnitude(frame: Frame, enc: Encoding): number {
  const { up, down } = stackExtent(frame, enc)
  return Math.max(up, down)
}
