/**
 * The map lens' five channel tables - bus/buscolor/branch/branchcolor/flow -
 * bridging the metrics, frames and values payloads into the small per-row
 * tables the glyph, layer and legend builders draw from. Fetches the frames
 * query and the five `useMapValues` queries, then bridges each channel's own
 * table through `useLastDefined` so a bucket mid-fetch keeps drawing its
 * last frame instead of blanking the map mid-scrub.
 */
import { useMemo, useRef } from "react"
import type { MapFrameSteps, MapGeoResponse, MapMetricsResponse } from "@/lib/api/client"
import { useMapFrames, useMapValues } from "@/lib/api/queries"
import { formatSourceRef, type ChannelResolution } from "./encoding"
import { metricsBranchTable, metricsBusTable, type BranchTable, type BusTable, valuesBranchTable, valuesBusTable } from "./model"
import { frameIndex, frameTables, frameValues, type Axis } from "./time"
import { attributeRefOf, attributeTimeVarying, type MapEncoding } from "./use-map-encoding"
import type { MapTime } from "./use-map-time"

/**
 * The frame index to read from a frames/values payload for the shared
 * `current` bucket start. Always row 0 for a static (non-time-varying)
 * values payload, since `frameValues` ignores the index there too. Null
 * when there's no bucket selected yet or the fetched block doesn't cover
 * `current`, telling the caller to keep drawing its last table instead of
 * blanking.
 */
function payloadFrameKey(steps: MapFrameSteps | null, current: number | undefined, axis: Axis | null): number | null {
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

export function useMapTables(args: {
  networkId: string
  carrier: string
  geo: MapGeoResponse | undefined
  metrics: MapMetricsResponse | undefined
  encoding: Pick<MapEncoding, "resolutions" | "framesEnabled">
  time: Pick<MapTime, "request" | "current" | "axis">
}): MapTables {
  const { networkId, carrier, geo, metrics, encoding, time } = args
  const { resolutions, framesEnabled } = encoding
  const { request, current, axis } = time

  const sizeAttribute = attributeRefOf(resolutions.size)
  const buscolorAttribute = attributeRefOf(resolutions.buscolor)
  const widthAttribute = attributeRefOf(resolutions.width)
  const branchcolorAttribute = attributeRefOf(resolutions.branchcolor)
  const flowAttribute = attributeRefOf(resolutions.flow)

  const { data: frames, error: framesError } = useMapFrames(networkId, carrier, request.step, request.window, framesEnabled)

  // Five fixed hooks, size/buscolor/width/branchcolor/flow, always run since
  // hooks can't be conditional, gating instead through the `enabled`
  // argument. A static attribute passes undefined/null for step/window so its
  // cache key stays fixed across every time-window shift, instead of
  // refetching the same row on each scroll or playback tick.
  const sizeValuesStep = attributeTimeVarying(resolutions.size) ? request.step : undefined
  const sizeValuesWindow = attributeTimeVarying(resolutions.size) ? request.window : null
  const { data: sizeValuesData, error: sizeValuesError } = useMapValues(
    networkId,
    sizeAttribute?.component,
    sizeAttribute?.name,
    sizeValuesStep,
    sizeValuesWindow,
    !!sizeAttribute,
  )
  const buscolorValuesStep = attributeTimeVarying(resolutions.buscolor) ? request.step : undefined
  const buscolorValuesWindow = attributeTimeVarying(resolutions.buscolor) ? request.window : null
  const { data: buscolorValuesData, error: buscolorValuesError } = useMapValues(
    networkId,
    buscolorAttribute?.component,
    buscolorAttribute?.name,
    buscolorValuesStep,
    buscolorValuesWindow,
    !!buscolorAttribute,
  )
  const widthValuesStep = attributeTimeVarying(resolutions.width) ? request.step : undefined
  const widthValuesWindow = attributeTimeVarying(resolutions.width) ? request.window : null
  const { data: widthValuesData, error: widthValuesError } = useMapValues(
    networkId,
    widthAttribute?.component,
    widthAttribute?.name,
    widthValuesStep,
    widthValuesWindow,
    !!widthAttribute,
  )
  const branchcolorValuesStep = attributeTimeVarying(resolutions.branchcolor) ? request.step : undefined
  const branchcolorValuesWindow = attributeTimeVarying(resolutions.branchcolor) ? request.window : null
  const { data: branchcolorValuesData, error: branchcolorValuesError } = useMapValues(
    networkId,
    branchcolorAttribute?.component,
    branchcolorAttribute?.name,
    branchcolorValuesStep,
    branchcolorValuesWindow,
    !!branchcolorAttribute,
  )
  const flowValuesStep = attributeTimeVarying(resolutions.flow) ? request.step : undefined
  const flowValuesWindow = attributeTimeVarying(resolutions.flow) ? request.window : null
  const { data: flowValuesData, error: flowValuesError } = useMapValues(
    networkId,
    flowAttribute?.component,
    flowAttribute?.name,
    flowValuesStep,
    flowValuesWindow,
    !!flowAttribute,
  )

  // A time-varying statistic resolves to no table unless it's energy_balance
  // or flow, the only two the frames payload carries (see `framesEnabled` in
  // use-map-encoding.ts), rather than silently drawing the wrong data. Each
  // memo's raw result runs through `useLastDefined` so a bucket whose fetch
  // hasn't landed yet keeps drawing the last table instead of blanking the
  // map mid-scrub.
  const busTableRaw = useMemo(() => {
    const res = resolutions.size
    if (res.state !== "active") return undefined
    if (res.ref.kind === "statistic") {
      if (res.entry.time_varying) {
        if (res.ref.name !== "energy_balance" || !frames) return undefined
        const k = payloadFrameKey(frames.steps, current, axis)
        return k === null ? undefined : frameTables(frames, k).buses
      }
      if (!metrics) return undefined
      return metricsBusTable(metrics, res.ref.name)
    }
    if (!sizeValuesData || !geo) return undefined
    const k = payloadFrameKey(sizeValuesData.steps, current, axis)
    return k === null ? undefined : valuesBusTable(sizeValuesData.name, frameValues(sizeValuesData, k), geo.carrier ?? "")
  }, [resolutions.size, metrics, frames, current, axis, sizeValuesData, geo])
  const busTable = useLastDefined(busTableRaw, bindingKeyOf(resolutions.size))

  const busColorTableRaw = useMemo(() => {
    const res = resolutions.buscolor
    if (res.state !== "active") return undefined
    if (res.ref.kind === "statistic") {
      if (res.entry.time_varying) {
        if (res.ref.name !== "energy_balance" || !frames) return undefined
        const k = payloadFrameKey(frames.steps, current, axis)
        return k === null ? undefined : frameTables(frames, k).buses
      }
      if (!metrics) return undefined
      return metricsBusTable(metrics, res.ref.name)
    }
    if (!buscolorValuesData || !geo) return undefined
    const k = payloadFrameKey(buscolorValuesData.steps, current, axis)
    return k === null ? undefined : valuesBusTable(buscolorValuesData.name, frameValues(buscolorValuesData, k), geo.carrier ?? "")
  }, [resolutions.buscolor, metrics, frames, current, axis, buscolorValuesData, geo])
  const busColorTable = useLastDefined(busColorTableRaw, bindingKeyOf(resolutions.buscolor))

  const branchTableRaw = useMemo(() => {
    const res = resolutions.width
    if (res.state !== "active") return undefined
    if (res.ref.kind === "statistic") {
      if (res.entry.time_varying) {
        if (res.ref.name !== "flow" || !frames) return undefined
        const k = payloadFrameKey(frames.steps, current, axis)
        return k === null ? undefined : frameTables(frames, k).branches
      }
      if (!metrics) return undefined
      return metricsBranchTable(metrics, res.ref.name)
    }
    if (!widthValuesData) return undefined
    const k = payloadFrameKey(widthValuesData.steps, current, axis)
    return k === null
      ? undefined
      : valuesBranchTable(widthValuesData.component, widthValuesData.name, frameValues(widthValuesData, k))
  }, [resolutions.width, metrics, frames, current, axis, widthValuesData])
  const branchTable = useLastDefined(branchTableRaw, bindingKeyOf(resolutions.width))

  const branchColorTableRaw = useMemo(() => {
    const res = resolutions.branchcolor
    if (res.state !== "active") return undefined
    if (res.ref.kind === "statistic") {
      if (res.entry.time_varying) {
        if (res.ref.name !== "flow" || !frames) return undefined
        const k = payloadFrameKey(frames.steps, current, axis)
        return k === null ? undefined : frameTables(frames, k).branches
      }
      if (!metrics) return undefined
      return metricsBranchTable(metrics, res.ref.name)
    }
    if (!branchcolorValuesData) return undefined
    const k = payloadFrameKey(branchcolorValuesData.steps, current, axis)
    return k === null
      ? undefined
      : valuesBranchTable(branchcolorValuesData.component, branchcolorValuesData.name, frameValues(branchcolorValuesData, k))
  }, [resolutions.branchcolor, metrics, frames, current, axis, branchcolorValuesData])
  const branchColorTable = useLastDefined(branchColorTableRaw, bindingKeyOf(resolutions.branchcolor))

  const flowTableRaw = useMemo(() => {
    const res = resolutions.flow
    if (res.state !== "active") return undefined
    if (res.ref.kind === "statistic") {
      if (res.entry.time_varying) {
        if (res.ref.name !== "flow" || !frames) return undefined
        const k = payloadFrameKey(frames.steps, current, axis)
        return k === null ? undefined : frameTables(frames, k).branches
      }
      if (!metrics) return undefined
      return metricsBranchTable(metrics, res.ref.name)
    }
    if (!flowValuesData) return undefined
    const k = payloadFrameKey(flowValuesData.steps, current, axis)
    return k === null
      ? undefined
      : valuesBranchTable(flowValuesData.component, flowValuesData.name, frameValues(flowValuesData, k))
  }, [resolutions.flow, metrics, frames, current, axis, flowValuesData])
  const flowTable = useLastDefined(flowTableRaw, bindingKeyOf(resolutions.flow))

  return {
    busTable,
    busColorTable,
    branchTable,
    branchColorTable,
    flowTable,
    error: framesError ?? sizeValuesError ?? buscolorValuesError ?? widthValuesError ?? branchcolorValuesError ?? flowValuesError,
  }
}
