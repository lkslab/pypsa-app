/**
 * The map lens' time axis: steps, ranges and window derivation, plus frame
 * aggregation over a selected range. Positions are hours since horizon.start
 * for a timestamp axis and 0-based snapshot indices otherwise. Pure module,
 * no side effects.
 */

import type { MapFramesResponse, MapHorizon, SourceValuesResponse } from "@/lib/api/client"
import type { BranchTable, BusTable } from "./model"

export type Step = "snapshot" | "h" | "D" | "W"

export const STEP_HOURS: Record<Step, number> = { snapshot: 1, h: 1, D: 24, W: 168 }

/** A time range in positions, end exclusive. */
export interface Range {
  start: number
  end: number
}

const LABEL_FORMAT = new Intl.DateTimeFormat("en-GB", {
  day: "numeric",
  month: "short",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
  timeZone: "UTC",
})

function clamp(value: number, lo: number, hi: number): number {
  return Math.min(Math.max(value, lo), hi)
}

/** An ISO string's epoch millis, treating an offset-less value as UTC - the server's naive-timestamp axis, never local time. */
function epochOf(value: string): number {
  const hasOffset = /Z$|[+-]\d{2}:\d{2}$/.test(value)
  return Date.parse(hasOffset ? value : `${value}Z`)
}

/** A raw axis value (ISO or position string) converted to a position. */
function positionOf(value: string, h: MapHorizon, datetime: boolean): number {
  if (datetime) return (epochOf(value) - epochOf(h.start)) / (60 * 60 * 1000)
  return Number(value) - Number(h.start)
}

/** A position converted back to a raw axis value (ISO or position string). */
function isoAt(position: number, h: MapHorizon, datetime: boolean): string {
  if (datetime) return new Date(epochOf(h.start) + position * 60 * 60 * 1000).toISOString()
  return String(position + Number(h.start))
}

/** Total positions covered by the horizon - hours since start for a timestamp axis, the snapshot count otherwise. */
export function horizonSpan(h: MapHorizon, datetime: boolean): number {
  return positionOf(h.end, h, datetime)
}

/** The default step for a span of this many hours - always "snapshot" off a timestamp axis. */
export function pickStep(spanHours: number, datetime: boolean): Step {
  if (!datetime) return "snapshot"
  if (spanHours <= 72) return "h"
  if (spanHours <= 24 * 90) return "D"
  return "W"
}

/**
 * A range from the `t` URL field ("<start>/<end>"), or the whole horizon for
 * an empty or unparsable field. Clamps into [0, span] and widens a range
 * narrower than one step to exactly one step, ending at the horizon instead
 * of overflowing past it.
 */
export function parseRange(field: string, h: MapHorizon, datetime: boolean, step: Step): Range {
  const span = horizonSpan(h, datetime)
  const whole: Range = { start: 0, end: span }
  if (!field) return whole

  const parts = field.split("/")
  if (parts.length !== 2 || !parts[0].trim() || !parts[1].trim()) return whole

  const startPos = positionOf(parts[0], h, datetime)
  const endPos = positionOf(parts[1], h, datetime)
  if (Number.isNaN(startPos) || Number.isNaN(endPos)) return whole

  let start = clamp(startPos, 0, span)
  let end = clamp(endPos, 0, span)

  const stepHours = STEP_HOURS[step]
  if (end - start < stepHours) {
    if (start + stepHours > span) {
      start = Math.max(0, span - stepHours)
      end = span
    } else {
      end = start + stepHours
    }
  }

  return { start, end }
}

/** The `t` URL field for a range - empty for the whole horizon, "<start>/<end>" otherwise. */
export function formatRange(r: Range, h: MapHorizon, datetime: boolean): string {
  const span = horizonSpan(h, datetime)
  if (r.start === 0 && r.end === span) return ""
  return `${isoAt(r.start, h, datetime)}/${isoAt(r.end, h, datetime)}`
}

/** A range floored/ceiled to step multiples and clamped into [0, span]. */
export function snapRange(r: Range, step: Step, span: number): Range {
  const stepHours = STEP_HOURS[step]
  const start = clamp(Math.floor(r.start / stepHours) * stepHours, 0, span)
  const end = clamp(Math.ceil(r.end / stepHours) * stepHours, 0, span)
  return { start, end }
}

/**
 * The ISO fetch window for the given range and step - null for every step
 * but "h" (daily, weekly and snapshot steps always request the whole
 * horizon). For "h" the range is snapped to whole days, padded 72 hours each
 * side, and clamped to the horizon.
 */
export function windowFor(r: Range, step: Step, h: MapHorizon): { start: string; end: string } | null {
  if (step !== "h") return null

  const span = horizonSpan(h, true)
  const days = snapRange(r, "D", span)
  const start = clamp(days.start - 72, 0, span)
  const end = clamp(days.end + 72, 0, span)
  return { start: isoAt(start, h, true), end: isoAt(end, h, true) }
}

/**
 * Indices of the steps overlapping [r.start, r.end). A step spans from its
 * own start position to the next step's start (the last step to the horizon
 * end), so a leading step whose start lies before the horizon - the
 * backend's date_trunc calendar buckets are Monday/midnight-anchored, so a
 * horizon starting mid-week or mid-day gives its first bucket a negative
 * start - is still included for a range that reaches back to position 0.
 */
export function stepIndices(steps: MapFramesResponse["steps"], r: Range, h: MapHorizon, datetime: boolean): number[] {
  const span = horizonSpan(h, datetime)
  const starts = steps.start.map((s) => positionOf(s, h, datetime))
  const indices: number[] = []
  for (let i = 0; i < starts.length; i++) {
    const start = starts[i]
    const end = i + 1 < starts.length ? starts[i + 1] : span
    if (start < r.end && end > r.start) indices.push(i)
  }
  return indices
}

/** A row's energy summed over the given step indices - null when every selected frame is null for it. */
function sumOverIndices(column: (number | null)[][], indices: number[], row: number): number | null {
  let sum = 0
  let any = false
  for (const k of indices) {
    const v = column[k][row]
    if (v !== null) {
      sum += v
      any = true
    }
  }
  return any ? sum : null
}

/** A row's flow, weighted by each step's snapshot weight, over the given step indices. */
function weightedMean(column: (number | null)[][], weight: number[], indices: number[], row: number): number | null {
  let num = 0
  let den = 0
  let any = false
  for (const k of indices) {
    const v = column[k][row]
    if (v !== null) {
      num += v * weight[k]
      den += weight[k]
      any = true
    }
  }
  if (!any || den === 0) return null
  return num / den
}

/**
 * Bus and branch tables aggregated over the given step indices - energy
 * summed per row, flow weighted by each step's snapshot weight. An empty
 * index list, like a row with no non-null selected frame, yields null
 * values while keeping the payload's row labels.
 */
export function aggregateFrames(frames: MapFramesResponse, indices: number[]): { buses: BusTable; branches: BranchTable } {
  const { buses, branches, steps } = frames
  const busValues = buses.bus.map((_, j) => sumOverIndices(buses.energy, indices, j))
  const branchValues = branches.name.map((_, i) => weightedMean(branches.flow, steps.weight, indices, i))
  return {
    buses: { bus: buses.bus, carrier: buses.carrier, value: busValues },
    branches: { component: branches.component, name: branches.name, value: branchValues },
  }
}

/** A values-payload cell coerced to a number - a string cell (never expected, pickers are numeric-only) is treated as null defensively. */
function numericCell(cell: number | string | null): number | null {
  return typeof cell === "number" ? cell : null
}

/**
 * One aggregated number per member of `values.name`, over the given step
 * indices. A non-time-varying payload (`steps: null`) has exactly one row,
 * the per-member value itself. A time-varying payload sums the selected
 * steps ("sum") or takes their snapshot-weight-weighted mean ("mean"), null
 * when every selected step is null for that member - see `sumOverIndices`
 * and `weightedMean`, which this reuses.
 */
export function aggregateValues(values: SourceValuesResponse, indices: number[]): (number | null)[] {
  if (values.steps === null) {
    return values.values[0]!.map(numericCell)
  }
  const column = values.values.map((row) => row.map(numericCell))
  const { weight } = values.steps
  return values.name.map((_, j) =>
    values.aggregation === "mean" ? weightedMean(column, weight, indices, j) : sumOverIndices(column, indices, j),
  )
}

/** The range shifted by one step, keeping its width, wrapping to start = 0 when the shifted end would pass the span. */
export function advance(r: Range, step: Step, span: number): Range {
  const stepHours = STEP_HOURS[step]
  const width = r.end - r.start
  const start = r.start + stepHours
  const end = r.end + stepHours
  if (end > span) return { start: 0, end: width }
  return { start, end }
}

/** A short label for a step's frame width. */
export function describeStep(step: Step): string {
  switch (step) {
    case "h":
      return "1 frame = 1 hour"
    case "D":
      return "1 day"
    case "W":
      return "1 week"
    case "snapshot":
      return "1 snapshot"
  }
}

/** A position rendered for display - a human date on a timestamp axis, "#<index>" otherwise. */
export function labelAt(position: number, h: MapHorizon, datetime: boolean): string {
  if (!datetime) return `#${position}`
  return LABEL_FORMAT.format(new Date(isoAt(position, h, true)))
}
