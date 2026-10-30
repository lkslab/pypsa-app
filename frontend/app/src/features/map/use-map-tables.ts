/** The map lens' five channel tables, one `useMapValues` query each, kept through `useLastDefined` so a mid-fetch bucket does not blank the map. */
import { useMemo, useRef } from "react"
import type { MapGeoResponse, MapSteps, SourceValuesResponse } from "@/lib/api/client"
import { useMapValues } from "@/lib/api/queries"
import { channelTarget, formatSourceRef, type Channel, type ChannelResolution } from "./encoding"
import { type BranchTable, type BusTable, valuesBranchTable, valuesBusTable } from "./model"
import { frameIndex, type Axis } from "./time"
import type { MapEncoding } from "./use-map-encoding"
import type { MapTime } from "./use-map-time"

/** The payload frame index for the `current` bucket, 0 for a static payload, null when not yet covered so the last table keeps drawing. */
function payloadFrameKey(steps: MapSteps | null, current: number | undefined, axis: Axis | null): number | null {
  if (steps === null) return 0
  if (current === undefined || !axis) return null
  return frameIndex(steps, current, axis.datetime)
}

/** A channel's binding identity - `off` for a non-active
 * resolution, else the source it resolves to. Two resolutions compare equal
 * under this exactly when `useLastDefined` below should keep bridging a
 * fetch gap between them. Anything else (the channel turned off, or got
 * rebound to a different statistic or attribute) is a fresh binding, not a gap. */
function bindingKeyOf(res: ChannelResolution): string {
  return res.state === "active" ? formatSourceRef(res.ref) : res.state
}

/**
 * The last non-undefined value seen for a given `key`, for the five
 * `*Table` memos below - keeps the map's last frame drawn while the block
 * containing a newly scrubbed-to bucket is still in flight, instead of
 * blanking mid-scrub. Scoped to `key` (a channel's `bindingKeyOf`), so a
 * channel turned off or rebound to a different source resets to its own
 * fresh (possibly undefined) value immediately, rather than keeping the
 * previous binding's table on screen.
 */
function useLastDefined<T>(value: T | undefined, key: string): T | undefined {
  const ref = useRef<{ key: string; value: T | undefined }>({ key, value })
  if (ref.current.key !== key) ref.current = { key, value }
  else if (value !== undefined) ref.current.value = value
  return ref.current.value
}

export interface MapTables {
  busTable: BusTable | undefined
  busColorTable: BusTable | undefined
  branchTable: BranchTable | undefined
  branchColorTable: BranchTable | undefined
  flowTable: BranchTable | undefined
  error: unknown
}

type MapTablesArgs = {
  projectId: string
  path: string
  carrier: string
  geo: MapGeoResponse | undefined
  encoding: Pick<MapEncoding, "resolutions">
  time: Pick<MapTime, "request" | "current" | "axis">
}

/** One channel's values query, step and window only for a time-varying source so a static one's cache key stays fixed. */
function useChannelValues(args: MapTablesArgs, channel: Channel) {
  const { projectId, path, carrier, encoding, time } = args
  const res = encoding.resolutions[channel]
  const timeVarying = res.state === "active" && res.entry.time_varying
  return useMapValues(
    projectId,
    path,
    carrier,
    channelTarget(channel),
    res.state === "active" ? formatSourceRef(res.ref) : undefined,
    timeVarying ? time.request.step : undefined,
    timeVarying ? time.request.window : null,
    res.state === "active",
  )
}

/** One channel's table: `build` over the frame of `data` at `current`, held through `useLastDefined`. */
function useChannelTable<T>(
  res: ChannelResolution,
  data: SourceValuesResponse | undefined,
  time: Pick<MapTime, "current" | "axis">,
  build: (values: SourceValuesResponse, k: number) => T,
): T | undefined {
  const { current, axis } = time
  const raw = useMemo(() => {
    if (res.state !== "active" || !data) return undefined
    const k = payloadFrameKey(data.steps, current, axis)
    return k === null ? undefined : build(data, k)
  }, [res, data, current, axis, build])
  return useLastDefined(raw, bindingKeyOf(res))
}

export function useMapTables(args: MapTablesArgs): MapTables {
  const { geo, encoding, time } = args
  const { resolutions } = encoding

  const size = useChannelValues(args, "size")
  const buscolor = useChannelValues(args, "buscolor")
  const width = useChannelValues(args, "width")
  const branchcolor = useChannelValues(args, "branchcolor")
  const flow = useChannelValues(args, "flow")

  const fallbackCarrier = geo?.carrier ?? ""
  const buildBus = useMemo(
    () => (values: SourceValuesResponse, k: number) => valuesBusTable(values, k, fallbackCarrier),
    [fallbackCarrier],
  )

  return {
    busTable: useChannelTable(resolutions.size, size.data, time, buildBus),
    busColorTable: useChannelTable(resolutions.buscolor, buscolor.data, time, buildBus),
    branchTable: useChannelTable(resolutions.width, width.data, time, valuesBranchTable),
    branchColorTable: useChannelTable(resolutions.branchcolor, branchcolor.data, time, valuesBranchTable),
    flowTable: useChannelTable(resolutions.flow, flow.data, time, valuesBranchTable),
    error: size.error ?? buscolor.error ?? width.error ?? branchcolor.error ?? flow.error,
  }
}
