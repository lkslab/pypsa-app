/**
 * The map lens' time axis, bucket resolutions, labels and request windows
 * for a single-point scrubber selection, plus frame lookup by bucket start.
 * Axis positions are epoch ms on a timestamp axis and integer ranks
 * otherwise. Pure module, no side effects.
 */

import type { MapFramesResponse, MapFrameSteps, MapSnapshotsResponse, SourceValuesResponse } from "@/lib/api/client"
import type { FramesWindow } from "@/lib/api/queries/networks"
import type { BranchTable, BusTable } from "./model"

export type Step = "all" | "M" | "W" | "D" | "snapshot"

export const STEPS: readonly Step[] = ["all", "M", "W", "D", "snapshot"]

export const STEP_LABEL: Record<Step, string> = {
  all: "All",
  M: "Month",
  W: "Week",
  D: "Day",
  snapshot: "Snapshot",
}

/** A single bucket selection, the resolution and its index into `bucketStarts(axis, step)`. */
export interface TimeSelection {
  step: Step
  index: number
}

export const ALL: TimeSelection = { step: "all", index: 0 }

/** The snapshot axis, positions in epoch ms (timestamp) or integer ranks (non-timestamp), ascending. */
export interface Axis {
  datetime: boolean
  snapshots: number[]
  start: number
  end: number
}

/** Bucket count per fine-resolution request window (`D`/`snapshot`). */
export const WINDOW_BUCKETS = 48

/** Below this pixels-per-tick ratio the strip draws a density band instead of individual ticks. */
export const BAND_PX = 3

/** Calendar step widths in hours, for comparing against the axis' median snapshot spacing. */
const CALENDAR_HOURS: Record<"M" | "W" | "D", number> = { M: 720, W: 168, D: 24 }

const MONTH_FORMAT = new Intl.DateTimeFormat("en-GB", { month: "short", year: "numeric", timeZone: "UTC" })
const DAY_FORMAT = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" })
const TIME_FORMAT = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "UTC" })

function clamp(value: number, lo: number, hi: number): number {
  return Math.min(Math.max(value, lo), hi)
}

/** An ISO string's epoch millis, treating an offset-less value as UTC - the server's naive-timestamp axis, never local time. */
function epochOf(value: string): number {
  const hasOffset = /Z$|[+-]\d{2}:\d{2}$/.test(value)
  return Date.parse(hasOffset ? value : `${value}Z`)
}

function truncDay(ms: number): number {
  const d = new Date(ms)
  return Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate())
}

/** The Monday 00:00 UTC on or before `ms`, matching DuckDB's `date_trunc('week')`. */
function truncWeek(ms: number): number {
  const day = truncDay(ms)
  const isoWeekday = new Date(day).getUTCDay() || 7 // Sunday (0) -> 7
  return day - (isoWeekday - 1) * 24 * 60 * 60 * 1000
}

function truncMonth(ms: number): number {
  const d = new Date(ms)
  return Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), 1)
}

/** The snapshot axis for a network - null when the network carries no horizon (no results). */
export function axisOf(res: MapSnapshotsResponse): Axis | null {
  if (res.horizon === null) return null
  const { datetime } = res
  const parse = (value: string): number => (datetime ? epochOf(value) : Number(value))
  return {
    datetime,
    snapshots: res.snapshots.map(parse),
    start: parse(res.horizon.start),
    end: parse(res.horizon.end),
  }
}

/** The median gap between consecutive snapshots, in hours - 1 with fewer than two snapshots. */
export function medianSpacingHours(axis: Axis): number {
  const { snapshots } = axis
  if (snapshots.length < 2) return 1
  const diffs: number[] = []
  for (let i = 1; i < snapshots.length; i++) diffs.push(snapshots[i]! - snapshots[i - 1]!)
  diffs.sort((a, b) => a - b)
  const mid = Math.floor(diffs.length / 2)
  const medianMs = diffs.length % 2 === 0 ? (diffs[mid - 1]! + diffs[mid]!) / 2 : diffs[mid]!
  return medianMs / (60 * 60 * 1000)
}

/** The steps worth offering for this axis - a calendar step only when it spans more than the median snapshot gap. */
export function offeredSteps(axis: Axis): Step[] {
  if (!axis.datetime) return ["all", "snapshot"]
  const spacing = medianSpacingHours(axis)
  const calendar = (["M", "W", "D"] as const).filter((step) => CALENDAR_HOURS[step] > spacing)
  return ["all", ...calendar, "snapshot"]
}

/** Every bucket start for a step, ascending - `all` is the whole horizon, `snapshot` is the raw axis, D/W/M are unique UTC calendar truncations. */
export function bucketStarts(axis: Axis, step: Step): number[] {
  if (step === "all") return [axis.start]
  if (step === "snapshot") return axis.snapshots
  const trunc = step === "D" ? truncDay : step === "W" ? truncWeek : truncMonth
  const starts = new Set<number>()
  for (const snapshot of axis.snapshots) starts.add(trunc(snapshot))
  return [...starts].sort((a, b) => a - b)
}

/** A bucket start rendered for display. */
export function bucketLabel(step: Step, start: number, datetime: boolean): string {
  if (step === "all") return "Whole horizon"
  if (!datetime) return `#${start}`
  const date = new Date(start)
  switch (step) {
    case "M":
      return MONTH_FORMAT.format(date)
    case "W":
      return `Week of ${DAY_FORMAT.format(date)}`
    case "D":
      return DAY_FORMAT.format(date)
    case "snapshot":
      return `${DAY_FORMAT.format(date)} ${TIME_FORMAT.format(date)}`
  }
}

/** A selection from the `t` URL field (`<step>/<start>`) - `ALL` for an empty, unparsable, unoffered-step or off-grid field. */
export function parseSelection(field: string, axis: Axis): TimeSelection {
  if (!field) return ALL
  const slash = field.indexOf("/")
  if (slash < 0) return ALL
  const step = field.slice(0, slash) as Step
  if (!offeredSteps(axis).includes(step)) return ALL
  const raw = field.slice(slash + 1)
  if (!raw.trim()) return ALL
  const start = axis.datetime ? epochOf(raw) : Number(raw)
  if (Number.isNaN(start)) return ALL
  const index = bucketStarts(axis, step).indexOf(start)
  if (index < 0) return ALL
  return { step, index }
}

/** The `t` URL field for a selection - empty for `all`, `<step>/<iso>` or `<step>/<rank>` otherwise. */
export function formatSelection(sel: TimeSelection, axis: Axis): string {
  if (sel.step === "all") return ""
  const start = bucketStarts(axis, sel.step)[sel.index]!
  return axis.datetime ? `${sel.step}/${new Date(start).toISOString()}` : `${sel.step}/${start}`
}

/** The map/frames and map/values request for a selection. */
export interface TimeRequest {
  step: Step
  window: FramesWindow | null
}

/**
 * The request for a selection - `all`, `M` and `W` (and every step off a
 * non-timestamp axis) fetch the whole horizon. `D` and `snapshot` fetch the
 * `WINDOW_BUCKETS`-bucket block containing the selected index, its last block
 * ending at the horizon end rather than the next block's start.
 */
export function requestFor(sel: TimeSelection, axis: Axis): TimeRequest {
  if (!axis.datetime || sel.step === "all" || sel.step === "M" || sel.step === "W") {
    return { step: sel.step, window: null }
  }
  const starts = bucketStarts(axis, sel.step)
  const n = starts.length
  const from = Math.floor(sel.index / WINDOW_BUCKETS) * WINDOW_BUCKETS
  const to = Math.min(from + WINDOW_BUCKETS, n)
  const iso = (value: number): string => new Date(value).toISOString()
  return {
    step: sel.step,
    window: { start: iso(starts[from]!), end: to < n ? iso(starts[to]!) : iso(axis.end) },
  }
}

/** The frame index whose `steps.start[k]` equals `start`, or null when none does. */
export function frameIndex(steps: MapFrameSteps, start: number, datetime: boolean): number | null {
  for (let k = 0; k < steps.start.length; k++) {
    const value = datetime ? epochOf(steps.start[k]!) : Number(steps.start[k])
    if (value === start) return k
  }
  return null
}

/** Bus and branch tables for one frame index, columns picked untouched (no aggregation). */
export function frameTables(frames: MapFramesResponse, k: number): { buses: BusTable; branches: BranchTable } {
  const { buses, branches } = frames
  return {
    buses: { bus: buses.bus, carrier: buses.carrier, value: buses.energy[k]! },
    branches: { component: branches.component, name: branches.name, value: branches.flow[k]! },
  }
}

/** A values-payload cell coerced to a number - a string cell (never expected, pickers are numeric-only) is treated as null defensively. */
function numericCell(cell: number | string | null): number | null {
  return typeof cell === "number" ? cell : null
}

/** One value per member of `values.name`, for one frame index - row 0 for a non-time-varying payload (`steps: null`), ignoring `k`. */
export function frameValues(values: SourceValuesResponse, k: number): (number | null)[] {
  const row = values.steps === null ? values.values[0]! : values.values[k]!
  return row.map(numericCell)
}

export type TickLayout = { kind: "band" } | { kind: "ticks"; x: number[] }

/** The strip's tick layout for a set of axis positions - a density band once ticks would sit closer than `BAND_PX` apart. */
export function tickLayout(times: number[], axis: Axis, widthPx: number): TickLayout {
  if (widthPx / times.length < BAND_PX) return { kind: "band" }
  const span = axis.end - axis.start
  return { kind: "ticks", x: times.map((t) => clamp((t - axis.start) / span, 0, 1)) }
}

/** A short `N snapshots · every <spacing>` summary - spacing dropped on a non-timestamp axis. */
export function densityText(axis: Axis): string {
  const count = axis.snapshots.length
  if (!axis.datetime) return `${count} snapshots`
  const hours = medianSpacingHours(axis)
  const days = hours / 24
  const weeks = days / 7
  let spacing: string
  if (hours < 24) {
    spacing = `${hours} h`
  } else if (Number.isInteger(days) && days < 7) {
    spacing = `${days} d`
  } else if (Number.isInteger(weeks)) {
    spacing = `${weeks} wk`
  } else {
    spacing = `${Math.round(hours)} h`
  }
  return `${count} snapshots · every ${spacing}`
}
