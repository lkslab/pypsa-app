/**
 * The map lens' URL-backed encoding state: the five channel bindings
 * (size/buscolor/width/branchcolor/flow), the pie/split/scale toggles and
 * the two colormaps, resolved against the source catalog into the booleans
 * MapView and its children key off.
 */
import { useCallback, useMemo } from "react"
import type { MapSourcesResponse } from "@/lib/api/client"
import { useSetTabState, useTabField } from "@/stores/tab-context"
import { parseColormap, type Colormap } from "./color-scale"
import {
  anyTimeVarying,
  formatSourceRef,
  parseSourceRef,
  pieApplicable,
  resolveChannel,
  splitApplicable,
  type Channel,
  type ChannelResolution,
  type SourceRef,
} from "./encoding"

/** The `{ component, name }` a channel's resolution points at when it's an active column source - null for a statistic, or any non-active resolution. */
export function columnRefOf(res: ChannelResolution): { component: string; name: string } | null {
  if (res.state !== "active" || res.ref.kind !== "column") return null
  return { component: res.ref.component, name: res.ref.name }
}

/** An active column's own time-varying flag, distinct from the statistic
 * check below - drives whether that channel's values query keys off the
 * shared step/window at all or stays on one static cache entry. */
export function columnTimeVarying(res: ChannelResolution): boolean {
  return res.state === "active" && res.ref.kind === "column" && res.entry.time_varying
}

export interface MapEncoding {
  resolutions: Record<Channel, ChannelResolution>
  allResolutions: ChannelResolution[]
  pie: boolean
  split: boolean
  scale: number
  grouped: boolean
  mono: boolean
  splitActive: boolean
  busColormap: Colormap
  branchColormap: Colormap
  timeVarying: boolean
  locked: boolean
  framesEnabled: boolean
  onChannel(channel: Channel, ref: SourceRef | null): void
  onPie(v: boolean): void
  onSplit(v: boolean): void
  onScale(s: number): void
  onBusColormap(c: Colormap): void
  onBranchColormap(c: Colormap): void
}

export function useMapEncoding(sources: MapSourcesResponse | undefined, hasResults: boolean): MapEncoding {
  const [sizeField] = useTabField("size", "")
  const [buscolorField] = useTabField("buscolor", "")
  const [widthField] = useTabField("width", "")
  const [branchcolorField] = useTabField("branchcolor", "")
  const [buscmapField, setBuscmapField] = useTabField("buscmap", "")
  const [branchcmapField, setBranchcmapField] = useTabField("branchcmap", "")
  const [flowField] = useTabField("flow", "")
  const [pieField] = useTabField("pie", "")
  const [splitField] = useTabField("split", "")
  const [scaleField, setScaleField] = useTabField("scale", "")
  const setTabState = useSetTabState()

  const scale = Number(scaleField) || 1
  // Pie defaults on (serialized only as "0"), split defaults off (serialized only as "1").
  const pie = pieField !== "0"
  const split = splitField === "1"

  const resolutions = useMemo<Record<Channel, ChannelResolution>>(
    () => ({
      size: resolveChannel(sources, "size", parseSourceRef(sizeField)),
      buscolor: resolveChannel(sources, "buscolor", parseSourceRef(buscolorField)),
      width: resolveChannel(sources, "width", parseSourceRef(widthField)),
      branchcolor: resolveChannel(sources, "branchcolor", parseSourceRef(branchcolorField)),
      flow: resolveChannel(sources, "flow", parseSourceRef(flowField)),
    }),
    [sources, sizeField, buscolorField, widthField, branchcolorField, flowField],
  )

  const onChannel = useCallback(
    (channel: Channel, ref: SourceRef | null) => setTabState({ [channel]: ref ? formatSourceRef(ref) : "" }),
    [setTabState],
  )
  const onPie = useCallback((v: boolean) => setTabState({ pie: v ? "" : "0" }), [setTabState])
  const onSplit = useCallback((v: boolean) => setTabState({ split: v ? "1" : "" }), [setTabState])
  const onScale = useCallback((s: number) => setScaleField(String(s)), [setScaleField])

  const busColormap = parseColormap(buscmapField)
  const branchColormap = parseColormap(branchcmapField)
  const onBusColormap = useCallback((c: Colormap) => setBuscmapField(c), [setBuscmapField])
  const onBranchColormap = useCallback((c: Colormap) => setBranchcmapField(c), [setBranchcmapField])

  // All five channels - size, buscolor, width, branchcolor, flow - are
  // resolved, fetched and drawn.
  const grouped = pieApplicable(resolutions.size) && pie
  const mono = resolutions.size.state === "active" && !grouped
  const splitActive = split && splitApplicable(resolutions.size)

  // The frames endpoint serves the only two time-varying statistics this
  // phase exposes, energy_balance (bus) and flow (branch). The values
  // endpoint serves column sources only (phase 1 contract), so an active
  // column never drives the frames request.
  const statisticTimeVarying = (res: ChannelResolution): boolean =>
    res.state === "active" && res.ref.kind === "statistic" && res.entry.time_varying
  const framesEnabled =
    (statisticTimeVarying(resolutions.size) ||
      statisticTimeVarying(resolutions.buscolor) ||
      statisticTimeVarying(resolutions.width) ||
      statisticTimeVarying(resolutions.branchcolor) ||
      statisticTimeVarying(resolutions.flow)) &&
    hasResults

  // Time strip mounts whenever any channel's resolution is time-varying
  // (chosen-not-resolved still counts, docking the strip locked). It locks
  // specifically when the driving choice needs a solve it doesn't have yet.
  const allResolutions = [resolutions.size, resolutions.buscolor, resolutions.width, resolutions.branchcolor, resolutions.flow]
  const timeVarying = anyTimeVarying(allResolutions)
  const locked = allResolutions.some((res) => res.state === "locked" && res.entry.time_varying)

  return {
    resolutions,
    allResolutions,
    pie,
    split,
    scale,
    grouped,
    mono,
    splitActive,
    busColormap,
    branchColormap,
    timeVarying,
    locked,
    framesEnabled,
    onChannel,
    onPie,
    onSplit,
    onScale,
    onBusColormap,
    onBranchColormap,
  }
}
