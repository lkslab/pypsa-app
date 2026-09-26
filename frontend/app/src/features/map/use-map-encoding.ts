/**
 * The map lens' URL-backed encoding state: the four picker channel bindings
 * (size/buscolor/width/branchcolor), the flow toggle, the pie/split/scale toggles and
 * the two colormaps, resolved against the source catalog into the booleans
 * MapView and its children key off.
 */
import { useCallback, useMemo } from "react"
import type { MapSourcesResponse } from "@/lib/api/client"
import { useSetTabState, useTabField } from "@/stores/tab-context"
import { parseColormap, type Colormap } from "./color-scale"
import {
  anyTimeVarying,
  flowEntry,
  formatSourceRef,
  NONE,
  pieApplicable,
  resolveChannel,
  resolveFlow,
  splitApplicable,
  type Channel,
  type ChannelResolution,
  type PickerChannel,
  type SourceRef,
} from "./encoding"

/** The `{ component, name }` a channel's resolution points at when it's an active attribute source - null for a statistic, or any non-active resolution. */
export function attributeRefOf(res: ChannelResolution): { component: string; name: string } | null {
  if (res.state !== "active" || res.ref.kind !== "attribute") return null
  return { component: res.ref.component, name: res.ref.name }
}

/** An active attribute's own time-varying flag, distinct from the statistic
 * check below - drives whether that channel's values query keys off the
 * shared step/window at all or stays on one static cache entry. */
export function attributeTimeVarying(res: ChannelResolution): boolean {
  return res.state === "active" && res.ref.kind === "attribute" && res.entry.time_varying
}

export interface MapEncoding {
  resolutions: Record<Channel, ChannelResolution>
  pie: boolean
  split: boolean
  scale: number
  grouped: boolean
  mono: boolean
  splitActive: boolean
  busColormap: Colormap
  branchColormap: Colormap
  timeVarying: boolean
  framesEnabled: boolean
  /** The catalog lists `flow`, i.e. the network is solved. */
  flowAvailable: boolean
  flowOn: boolean
  onChannel(channel: PickerChannel, ref: SourceRef | null): void
  onFlow(v: boolean): void
  onPie(v: boolean): void
  onSplit(v: boolean): void
  onScale(s: number): void
  onBusColormap(c: Colormap): void
  onBranchColormap(c: Colormap): void
}

export function useMapEncoding(sources: MapSourcesResponse | undefined): MapEncoding {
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
  // Flow defaults on wherever it is listed (serialized only as "0").
  const flowAvailable = flowEntry(sources) !== undefined
  const flowOn = flowAvailable && flowField !== "0"

  const resolutions = useMemo<Record<Channel, ChannelResolution>>(
    () => ({
      size: resolveChannel(sources, "size", sizeField),
      buscolor: resolveChannel(sources, "buscolor", buscolorField),
      width: resolveChannel(sources, "width", widthField),
      branchcolor: resolveChannel(sources, "branchcolor", branchcolorField),
      flow: resolveFlow(sources, flowOn),
    }),
    [sources, sizeField, buscolorField, widthField, branchcolorField, flowOn],
  )

  const onChannel = useCallback(
    (channel: PickerChannel, ref: SourceRef | null) => setTabState({ [channel]: ref ? formatSourceRef(ref) : NONE }),
    [setTabState],
  )
  const onFlow = useCallback((v: boolean) => setTabState({ flow: v ? "" : "0" }), [setTabState])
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
  // endpoint serves attribute sources only (phase 1 contract), so an active
  // attribute never drives the frames request.
  const statisticTimeVarying = (res: ChannelResolution): boolean =>
    res.state === "active" && res.ref.kind === "statistic" && res.entry.time_varying
  // The catalog lists a time-varying statistic only on a solved network, so
  // an active one implies results.
  const framesEnabled =
    statisticTimeVarying(resolutions.size) ||
    statisticTimeVarying(resolutions.buscolor) ||
    statisticTimeVarying(resolutions.width) ||
    statisticTimeVarying(resolutions.branchcolor) ||
    statisticTimeVarying(resolutions.flow)

  // The time strip mounts whenever any channel's active resolution is time-varying.
  const allResolutions = [resolutions.size, resolutions.buscolor, resolutions.width, resolutions.branchcolor, resolutions.flow]
  const timeVarying = anyTimeVarying(allResolutions)

  return {
    resolutions,
    pie,
    split,
    scale,
    grouped,
    mono,
    splitActive,
    busColormap,
    branchColormap,
    timeVarying,
    framesEnabled,
    flowAvailable,
    flowOn,
    onChannel,
    onFlow,
    onPie,
    onSplit,
    onScale,
    onBusColormap,
    onBranchColormap,
  }
}
