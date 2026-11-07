/**
 * The map's time axis, bucket resolutions, labels and request windows
 * for a single-point scrubber selection, plus frame lookup by bucket start.
 * The axis is the `map/snapshots` response parsed once: positions are
 * epoch ms on a timestamp axis and index values otherwise, the calendar
 * bucket starts and the offered steps come from the server as they are.
 * Pure module, no side effects.
 */

import type { MapSteps, MapSnapshotsResponse, SourceValuesResponse, Step } from "@/lib/api/types"
import type { TimeWindow } from "@/lib/api/queries"

export type { Step }

/** The steps with server-computed bucket starts, the keys of `MapSnapshotsResponse.steps`. */
export type CalendarStep = Extract<Step, "M" | "W" | "D">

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

/** The snapshot axis, positions in epoch ms (timestamp) or index values (non-timestamp), ascending. */
export interface Axis {
  datetime: boolean
  snapshots: number[]
  start: number
  end: number
  /** Each calendar step's bucket starts, empty off a non-timestamp axis. */
  buckets: Record<CalendarStep, number[]>
  /** The steps the strip offers, in button order. */
  offered: Step[]
}

/** Bucket count per fine-resolution request window (`D`/`snapshot`). */
const WINDOW_BUCKETS = 48

/** Below this pixels-per-tick ratio the strip draws a density band instead of individual ticks. */
const BAND_PX = 3

const MONTH_FORMAT = new Intl.DateTimeFormat("en-GB", {
  month: "short",
  year: "numeric",
  timeZone: "UTC",
})
const DAY_FORMAT = new Intl.DateTimeFormat("en-GB", {
  day: "numeric",
  month: "short",
  year: "numeric",
  timeZone: "UTC",
})
const TIME_FORMAT = new Intl.DateTimeFormat("en-GB", {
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

/** The snapshot axis for a network - null when the network carries no horizon (no results). */
export function axisOf(res: MapSnapshotsResponse): Axis | null {
  if (res.horizon === null) return null
  const { datetime } = res
  const parse = (value: string): number => (datetime ? epochOf(value) : Number(value))
  const starts = (step: CalendarStep): number[] => (res.steps[step] ?? []).map(parse)
  return {
    datetime,
    snapshots: res.snapshots.map(parse),
    start: parse(res.horizon.start),
    end: parse(res.horizon.end),
    buckets: { M: starts("M"), W: starts("W"), D: starts("D") },
    offered: res.offered,
  }
}

/** Every bucket start for a step, ascending, from the server for D/W/M. */
export function bucketStarts(axis: Axis, step: Step): number[] {
  if (step === "all") return [axis.start]
  if (step === "snapshot") return axis.snapshots
  return axis.buckets[step]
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
  if (!axis.offered.includes(step)) return ALL
  const raw = field.slice(slash + 1)
  if (!raw.trim()) return ALL
  const start = axis.datetime ? epochOf(raw) : Number(raw)
  if (Number.isNaN(start)) return ALL
  const index = bucketStarts(axis, step).indexOf(start)
  if (index < 0) return ALL
  return { step, index }
}

/** The `t` URL field for a selection - empty for `all`, `<step>/<iso>` or `<step>/<index>` otherwise. */
export function formatSelection(sel: TimeSelection, axis: Axis): string {
  if (sel.step === "all") return ""
  const start = bucketStarts(axis, sel.step)[sel.index]!
  return axis.datetime ? `${sel.step}/${new Date(start).toISOString()}` : `${sel.step}/${start}`
}

/** The map/values request for a selection. */
export interface TimeRequest {
  step: Step
  window: TimeWindow | null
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
export function frameIndex(steps: MapSteps, start: number, datetime: boolean): number | null {
  for (let k = 0; k < steps.start.length; k++) {
    const value = datetime ? epochOf(steps.start[k]!) : Number(steps.start[k])
    if (value === start) return k
  }
  return null
}

/** One value per member at frame `k`, row 0 for a payload with `steps: null`. */
export function frameValues(values: SourceValuesResponse, k: number): (number | null)[] {
  return values.steps === null ? values.values[0]! : values.values[k]!
}

export type TickLayout = { kind: "band" } | { kind: "ticks"; x: number[] }

/** The strip's tick layout for a set of axis positions - a density band once ticks would sit closer than `BAND_PX` apart. */
export function tickLayout(times: number[], axis: Axis, widthPx: number): TickLayout {
  if (widthPx / times.length < BAND_PX) return { kind: "band" }
  const span = axis.end - axis.start
  return { kind: "ticks", x: times.map((t) => clamp((t - axis.start) / span, 0, 1)) }
}

/** The strip's `N snapshots` summary. */
export function densityText(axis: Axis): string {
  return `${axis.snapshots.length} snapshots`
}
