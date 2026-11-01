/**
 * The map lens' URL-backed encoding state: the four picker channel bindings
 * (size/buscolor/width/branchcolor), the flow toggle, the pie/split/scale toggles and
 * the two colormaps, resolved against the source catalog into the booleans
 * MapView and its children key off.
 */
import { useCallback, useMemo } from "react"
import type { MapSourcesResponse } from "@/lib/api/client"
import { useSetFields, useTabField } from "@/workspace"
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
  /** The catalog lists `transmission`, i.e. the network is solved. */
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
  const [sizeField] = useTabField("size")
  const [buscolorField] = useTabField("buscolor")
  const [widthField] = useTabField("width")
  const [branchcolorField] = useTabField("branchcolor")
  const [buscmapField, setBuscmapField] = useTabField("buscmap")
  const [branchcmapField, setBranchcmapField] = useTabField("branchcmap")
  const [flowField] = useTabField("flow")
  const [pieField] = useTabField("pie")
  const [splitField] = useTabField("split")
  const [scaleField, setScaleField] = useTabField("scale")
  const setFields = useSetFields()

  const scale = Number(scaleField) || 1
  const pie = pieField === "1"
  const split = splitField === "1"
  const flowAvailable = flowEntry(sources) !== undefined
  const flowOn = flowAvailable && flowField === "1"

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
    (channel: PickerChannel, ref: SourceRef | null) => setFields({ [channel]: ref ? formatSourceRef(ref) : NONE }),
    [setFields],
  )
  const onFlow = useCallback((v: boolean) => setFields({ flow: v ? "1" : "0" }), [setFields])
  const onPie = useCallback((v: boolean) => setFields({ pie: v ? "1" : "0" }), [setFields])
  const onSplit = useCallback((v: boolean) => setFields({ split: v ? "1" : "0" }), [setFields])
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
