/** The map's five channel tables, one `useMapValues` query each, kept through `useLastDefined` so a mid-fetch bucket does not blank the map. */
import { useMemo, useRef } from "react"
import type { MapGeoResponse, MapSteps, SourceValuesResponse } from "@/lib/api/types"
import { useMapValues } from "@/lib/api/queries"
import {
  channelTarget,
  formatSourceRef,
  type Channel,
  type ChannelResolution,
} from "../encoding/model"
import type { MapEncoding } from "../encoding/use-encoding"
import { frameIndex, type Axis } from "../time/axis"
import type { MapTime } from "../time/use-time"
import { type BranchTable, type BusTable, valuesBranchTable, valuesBusTable } from "./tables"

/** The payload frame index for the `current` bucket, 0 for a static payload, null when not yet covered so the last table keeps drawing. */
function payloadFrameKey(
  steps: MapSteps | null,
  current: number | undefined,
  axis: Axis | null,
): number | null {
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

export interface MapData {
  busTable: BusTable | undefined
  busColorTable: BusTable | undefined
  branchTable: BranchTable | undefined
  branchColorTable: BranchTable | undefined
  flowTable: BranchTable | undefined
  error: unknown
}

type MapDataArgs = {
  projectId: string
  path: string
  carrier: string
  geo: MapGeoResponse | undefined
  encoding: Pick<MapEncoding, "resolutions">
  time: Pick<MapTime, "request" | "current" | "axis">
}

/** One channel's values query, step and window only for a time-varying source so a static one's cache key stays fixed. */
function useChannelValues(args: MapDataArgs, channel: Channel) {
  const { projectId, path, carrier, encoding, time } = args
  const res = encoding.resolutions[channel]
  const timeVarying = res.state === "active" && res.entry.time_varying
  return useMapValues(
    projectId,
    path,
    carrier,
    channelTarget(channel),
    res.state === "active" ? res.entry : undefined,
    timeVarying ? time.request.step : undefined,
    timeVarying ? time.request.window : null,
    { enabled: res.state === "active", throwOnError: false },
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

export function useData(args: MapDataArgs): MapData {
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

  const busTable = useChannelTable(resolutions.size, size.data, time, buildBus)
  const busColorTable = useChannelTable(resolutions.buscolor, buscolor.data, time, buildBus)
  const branchTable = useChannelTable(resolutions.width, width.data, time, valuesBranchTable)
  const branchColorTable = useChannelTable(
    resolutions.branchcolor,
    branchcolor.data,
    time,
    valuesBranchTable,
  )
  const flowTable = useChannelTable(resolutions.flow, flow.data, time, valuesBranchTable)
  const error = size.error ?? buscolor.error ?? width.error ?? branchcolor.error ?? flow.error

  // One object per distinct set of tables, so the glyph stage's memo downstream keys on it.
  return useMemo(
    () => ({ busTable, busColorTable, branchTable, branchColorTable, flowTable, error }),
    [busTable, busColorTable, branchTable, branchColorTable, flowTable, error],
  )
}
