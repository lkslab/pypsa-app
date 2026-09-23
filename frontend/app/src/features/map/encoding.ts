/**
 * The map encoding model: source references, catalog resolution against
 * `/map/sources`, and the picker vocabulary built from it. Pure, no
 * rendering - the picker, toolbar and MapView consume plain values from
 * here without touching the catalog payload directly.
 */

import type { MapSourcesResponse, SourceEntry } from "@/lib/api/client"
import { humanize } from "@/lib/format"

export type SourceRef =
  | { kind: "statistic"; name: string }
  | { kind: "column"; component: string; name: string }

export type BusChannel = "size" | "buscolor"
export type BranchChannel = "width" | "branchcolor" | "flow"
export type Channel = BusChannel | BranchChannel

export type ChannelResolution =
  | { state: "off" }
  | { state: "unknown" }
  | { state: "locked"; ref: SourceRef; entry: SourceEntry }
  | { state: "active"; ref: SourceRef; entry: SourceEntry }

export interface PickerItem {
  ref: SourceRef
  label: string
  unit: string | null
  timeVarying: boolean
  locked: boolean
}

export interface PickerGroup {
  label: string
  items: PickerItem[]
}

const BUS_CHANNELS: readonly BusChannel[] = ["size", "buscolor"]

const BRANCH_COLUMN_COMPONENTS = ["Line", "Link", "Transformer"] as const

function isBusChannel(channel: Channel): channel is BusChannel {
  return (BUS_CHANNELS as readonly Channel[]).includes(channel)
}

/** `"s:flow"` -> a statistic ref, `"c:Line.s_nom"` -> a column ref (the first `.` separates component from name). Anything else is malformed. */
export function parseSourceRef(field: string): SourceRef | null {
  if (field.startsWith("s:")) {
    const name = field.slice(2)
    return name ? { kind: "statistic", name } : null
  }
  if (field.startsWith("c:")) {
    const rest = field.slice(2)
    const dot = rest.indexOf(".")
    if (dot <= 0 || dot === rest.length - 1) return null
    return { kind: "column", component: rest.slice(0, dot), name: rest.slice(dot + 1) }
  }
  return null
}

/** The exact inverse of `parseSourceRef`. */
export function formatSourceRef(ref: SourceRef): string {
  return ref.kind === "statistic" ? `s:${ref.name}` : `c:${ref.component}.${ref.name}`
}

/** The statistic group (`sources.statistics[...]`) a channel resolves statistic refs against. */
function statisticGroup(channel: Channel): "bus" | "branch" {
  return isBusChannel(channel) ? "bus" : "branch"
}

/** Whether a column ref's component is valid for this channel's group (bus allows only `Bus`, branch allows `Line`/`Link`/`Transformer`). */
function componentAllowed(channel: Channel, component: string): boolean {
  return isBusChannel(channel) ? component === "Bus" : (BRANCH_COLUMN_COMPONENTS as readonly string[]).includes(component)
}

function findEntry(sources: MapSourcesResponse, channel: Channel, ref: SourceRef): SourceEntry | undefined {
  if (ref.kind === "statistic") {
    return sources.statistics[statisticGroup(channel)]?.find((e) => e.name === ref.name)
  }
  if (!componentAllowed(channel, ref.component)) return undefined
  // dtype === "numeric" only - the picker never offers a categorical column,
  // so a deep-linked one must not resolve either (there's nothing to draw).
  return sources.columns[ref.component]?.find((e) => e.name === ref.name && e.dtype === "numeric")
}

/** Whether an entry needs a solve it doesn't have. Shared by `resolveChannel` and `toPickerItem` so the rule lives in one place. */
function isLocked(entry: SourceEntry, hasResults: boolean): boolean {
  return entry.needs_results && !hasResults
}

/**
 * Resolves a source ref against the catalog for one channel. `sources`
 * undefined (catalog not loaded yet) resolves any non-null ref to
 * `"unknown"` rather than throwing; a null ref is always `"off"`.
 */
export function resolveChannel(
  sources: MapSourcesResponse | undefined,
  channel: Channel,
  ref: SourceRef | null,
): ChannelResolution {
  if (ref === null) return { state: "off" }
  if (!sources) return { state: "unknown" }
  const entry = findEntry(sources, channel, ref)
  if (!entry) return { state: "unknown" }
  if (isLocked(entry, sources.has_results)) return { state: "locked", ref, entry }
  return { state: "active", ref, entry }
}

function toPickerItem(entry: SourceEntry, ref: SourceRef, hasResults: boolean): PickerItem {
  return {
    ref,
    label: humanize(entry.name),
    unit: entry.unit,
    timeVarying: entry.time_varying,
    locked: isLocked(entry, hasResults),
  }
}

/**
 * The picker vocabulary for one channel: numeric-only entries (every phase 2
 * channel is a magnitude), grouped "Statistics" first, then "Columns" for a
 * bus channel or one "<Component> columns" group per component actually
 * present in the catalog for a branch channel.
 */
export function pickerGroups(sources: MapSourcesResponse | undefined, channel: Channel): PickerGroup[] {
  if (!sources) return []
  const groups: PickerGroup[] = []

  const statistics = (sources.statistics[statisticGroup(channel)] ?? []).filter((e) => e.dtype === "numeric")
  if (statistics.length > 0) {
    groups.push({
      label: "Statistics",
      items: statistics.map((entry) =>
        toPickerItem(entry, { kind: "statistic", name: entry.name }, sources.has_results),
      ),
    })
  }

  if (isBusChannel(channel)) {
    const columns = (sources.columns.Bus ?? []).filter((e) => e.dtype === "numeric")
    if (columns.length > 0) {
      groups.push({
        label: "Columns",
        items: columns.map((entry) =>
          toPickerItem(entry, { kind: "column", component: "Bus", name: entry.name }, sources.has_results),
        ),
      })
    }
  } else {
    for (const component of BRANCH_COLUMN_COMPONENTS) {
      const columns = (sources.columns[component] ?? []).filter((e) => e.dtype === "numeric")
      if (columns.length === 0) continue
      groups.push({
        label: `${component} columns`,
        items: columns.map((entry) =>
          toPickerItem(entry, { kind: "column", component, name: entry.name }, sources.has_results),
        ),
      })
    }
  }

  return groups
}

/** The humanized entry name for a locked or active resolution, null otherwise. */
export function channelLabel(res: ChannelResolution): string | null {
  return res.state === "locked" || res.state === "active" ? humanize(res.entry.name) : null
}

/** The entry's unit for a locked or active resolution, empty otherwise. */
export function channelUnit(res: ChannelResolution): string {
  return res.state === "locked" || res.state === "active" ? (res.entry.unit ?? "") : ""
}

/** True only for an active statistic - a column resolution has no per-carrier rows to draw. */
export function pieApplicable(res: ChannelResolution): boolean {
  return res.state === "active" && res.ref.kind === "statistic"
}

/** True only when the resolution is active and its entry is signed. */
export function splitApplicable(res: ChannelResolution): boolean {
  return res.state === "active" && res.entry.signed
}

/**
 * Whether any resolution is time-varying. A locked (chosen but not yet
 * resolvable) entry still counts, matching the shipped chosen-not-resolved
 * rule for docking the time strip.
 */
export function anyTimeVarying(resolutions: ChannelResolution[]): boolean {
  return resolutions.some((res) => (res.state === "locked" || res.state === "active") && res.entry.time_varying)
}
