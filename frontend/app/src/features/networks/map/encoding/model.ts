/**
 * The map encoding model: source references, catalog resolution against
 * `/map/sources`, and the picker vocabulary built from it. Pure, no
 * rendering - the picker, toolbar and MapView consume plain values from
 * here without touching the catalog payload directly.
 */

import type { MapSourcesResponse, MapTarget, SourceEntry } from "@/lib/api/types"

export type SourceRef =
  | { kind: "statistic"; name: string }
  | { kind: "attribute"; component: string; name: string }

type BusChannel = "size" | "buscolor"
type BranchChannel = "width" | "branchcolor" | "flow"
export type Channel = BusChannel | BranchChannel
/** The channels bound through a source picker, flow being a toggle. */
export type PickerChannel = Exclude<Channel, "flow">

export type ChannelResolution =
  | { state: "off" }
  | { state: "active"; ref: SourceRef; entry: SourceEntry }

export interface PickerItem {
  ref: SourceRef
  label: string
  unit: string | null
  timeVarying: boolean
  description: string | null
}

export interface PickerGroup {
  label: string
  items: PickerItem[]
}

/** The field an explicitly emptied channel stores, since an empty field means the default. */
export const NONE = "none"

/** Each channel's default statistics in order of preference, the first the catalog lists wins. */
const DEFAULTS: Record<PickerChannel, readonly string[]> = {
  size: ["optimal_capacity", "installed_capacity"],
  width: ["optimal_capacity", "installed_capacity"],
  buscolor: [],
  branchcolor: [],
}

const FLOW: SourceRef = { kind: "statistic", name: "transmission" }

const BUS_CHANNELS: readonly BusChannel[] = ["size", "buscolor"]

const BRANCH_ATTRIBUTE_COMPONENTS = ["Line", "Link", "Transformer"] as const

function isBusChannel(channel: Channel): channel is BusChannel {
  return (BUS_CHANNELS as readonly Channel[]).includes(channel)
}

/** Parses `s:<statistic>` or `a:<Component>.<attribute>` (split at the first `.`), anything else is malformed. */
function parseSourceRef(field: string): SourceRef | null {
  if (field.startsWith("s:")) {
    const name = field.slice(2)
    return name ? { kind: "statistic", name } : null
  }
  if (field.startsWith("a:")) {
    const rest = field.slice(2)
    const dot = rest.indexOf(".")
    if (dot <= 0 || dot === rest.length - 1) return null
    return { kind: "attribute", component: rest.slice(0, dot), name: rest.slice(dot + 1) }
  }
  return null
}

/** The exact inverse of `parseSourceRef`. */
export function formatSourceRef(ref: SourceRef): string {
  return ref.kind === "statistic" ? `s:${ref.name}` : `a:${ref.component}.${ref.name}`
}

/** The target (`sources.statistics[...]` group and `map/values` target) a channel reads. */
export function channelTarget(channel: Channel): MapTarget {
  return isBusChannel(channel) ? "bus" : "branch"
}

/** Whether an attribute ref's component is valid for this channel's group (bus allows only `Bus`, branch allows `Line`/`Link`/`Transformer`). */
function componentAllowed(channel: Channel, component: string): boolean {
  return isBusChannel(channel)
    ? component === "Bus"
    : (BRANCH_ATTRIBUTE_COMPONENTS as readonly string[]).includes(component)
}

function findEntry(
  sources: MapSourcesResponse,
  channel: Channel,
  ref: SourceRef,
): SourceEntry | undefined {
  if (ref.kind === "statistic") {
    return sources.statistics[channelTarget(channel)]?.find((e) => e.name === ref.name)
  }
  if (!componentAllowed(channel, ref.component)) return undefined
  // dtype === "numeric" only - the picker never offers a categorical attribute,
  // so a deep-linked one must not resolve either (there's nothing to draw).
  return sources.attributes[ref.component]?.find(
    (e) => e.name === ref.name && e.dtype === "numeric",
  )
}

/** Resolves a raw tab field, falling back to the channel's default unless it is `NONE` or a ref the catalog holds. */
export function resolveChannel(
  sources: MapSourcesResponse | undefined,
  channel: PickerChannel,
  field: string,
): ChannelResolution {
  if (!sources || field === NONE) return { state: "off" }
  const ref = parseSourceRef(field)
  const entry = ref && findEntry(sources, channel, ref)
  if (ref && entry) return { state: "active", ref, entry }
  for (const name of DEFAULTS[channel]) {
    const fallback: SourceRef = { kind: "statistic", name }
    const found = findEntry(sources, channel, fallback)
    if (found) return { state: "active", ref: fallback, entry: found }
  }
  return { state: "off" }
}

/** The flow statistic's entry, present only when the catalog lists it (a solved network). */
export function flowEntry(sources: MapSourcesResponse | undefined): SourceEntry | undefined {
  return sources && findEntry(sources, "flow", FLOW)
}

/** The flow channel, the `transmission` statistic when switched on and listed. */
export function resolveFlow(
  sources: MapSourcesResponse | undefined,
  on: boolean,
): ChannelResolution {
  const entry = flowEntry(sources)
  return on && entry ? { state: "active", ref: FLOW, entry } : { state: "off" }
}

/** The display name PyPSA gives an entry, falling back to its raw name. */
function entryLabel(entry: SourceEntry): string {
  return entry.label ?? entry.name
}

function toPickerItem(entry: SourceEntry, ref: SourceRef): PickerItem {
  return {
    ref,
    label: entryLabel(entry),
    unit: entry.unit,
    timeVarying: entry.time_varying,
    description: entry.description ?? null,
  }
}

/**
 * The picker vocabulary for one channel: numeric-only entries (every phase 2
 * channel is a magnitude), grouped "Statistics" first, then "Attributes" for a
 * bus channel or one "<Component> attributes" group per component actually
 * present in the catalog for a branch channel.
 */
export function pickerGroups(
  sources: MapSourcesResponse | undefined,
  channel: PickerChannel,
): PickerGroup[] {
  if (!sources) return []
  const groups: PickerGroup[] = []

  const statistics = (sources.statistics[channelTarget(channel)] ?? []).filter(
    (e) => e.dtype === "numeric",
  )
  if (statistics.length > 0) {
    groups.push({
      label: "Statistics",
      items: statistics.map((entry) =>
        toPickerItem(entry, { kind: "statistic", name: entry.name }),
      ),
    })
  }

  if (isBusChannel(channel)) {
    const attributes = (sources.attributes.Bus ?? []).filter((e) => e.dtype === "numeric")
    if (attributes.length > 0) {
      groups.push({
        label: "Attributes",
        items: attributes.map((entry) =>
          toPickerItem(entry, { kind: "attribute", component: "Bus", name: entry.name }),
        ),
      })
    }
  } else {
    for (const component of BRANCH_ATTRIBUTE_COMPONENTS) {
      const attributes = (sources.attributes[component] ?? []).filter((e) => e.dtype === "numeric")
      if (attributes.length === 0) continue
      groups.push({
        label: `${component} attributes`,
        items: attributes.map((entry) =>
          toPickerItem(entry, { kind: "attribute", component, name: entry.name }),
        ),
      })
    }
  }

  return groups
}

/** The display name of an active resolution's entry, null otherwise. */
export function channelLabel(res: ChannelResolution): string | null {
  return res.state === "active" ? entryLabel(res.entry) : null
}

/** The entry's unit for an active resolution, empty otherwise. */
export function channelUnit(res: ChannelResolution): string {
  return res.state === "active" ? (res.entry.unit ?? "") : ""
}

/** True only for an active statistic - an attribute resolution has no per-carrier rows to draw. */
export function pieApplicable(res: ChannelResolution): boolean {
  return res.state === "active" && res.ref.kind === "statistic"
}

/** True only when the resolution is active and its entry is signed. */
export function splitApplicable(res: ChannelResolution): boolean {
  return res.state === "active" && res.entry.signed
}

/** Whether any active resolution is time-varying. */
export function anyTimeVarying(resolutions: ChannelResolution[]): boolean {
  return resolutions.some((res) => res.state === "active" && res.entry.time_varying)
}
