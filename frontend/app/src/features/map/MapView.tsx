/**
 * The map lens, one maplibre-gl basemap with a deck.gl overlay drawing bus
 * pies and branch edges for one carrier. Everything interactive (click,
 * lasso, search, hover) is driven imperatively off the map and overlay refs,
 * since neither library is a React citizen. The pure pieces it calls into
 * (selection, geometry, model, glyphs, layers) stay unit tested even though
 * this file is not.
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react"
import { Map as MaplibreMap } from "maplibre-gl"
import { MapboxOverlay, type MapboxOverlayProps } from "@deck.gl/mapbox"
import { Alert, AlertDescription } from "@/components/ui/alert"
import { Button } from "@/components/ui/button"
import { Spinner } from "@/components/ui/spinner"
import { errorMessage, type MapFrameSteps } from "@/lib/api/client"
import {
  useMapFrames,
  useMapGeo,
  useMapMetrics,
  useMapSnapshots,
  useMapSources,
  useMapValues,
  useVersion,
} from "@/lib/api/queries"
import { useCarrierColors } from "@/lib/registry/carriers"
import { useIsDark } from "@/stores/theme"
import { useSetTabState, useTabField, useTabState } from "@/stores/tab-context"
import { colorScale, parseColormap, type Colormap } from "./color-scale"
import {
  channelLabel,
  channelUnit,
  formatSourceRef,
  parseSourceRef,
  pieApplicable,
  resolveChannel,
  splitApplicable,
  anyTimeVarying,
  type Channel,
  type ChannelResolution,
  type SourceRef,
} from "./encoding"
import { bounds, lassoHits, type LngLat } from "./geometry"
import { branchKeys, buildLayers, maxAbs, type BranchKey } from "./layers"
import { MapHoverCard, type HoverTarget } from "./hover"
import { MapInspector, type InspectorTarget } from "./inspector"
import { MapLegend, type LegendColorbar } from "./legend"
import {
  branchValues,
  busColorValues,
  busGlyphs,
  glyphCarriers,
  glyphSize,
  metricsBranchTable,
  metricsBusTable,
  valuesBranchTable,
  valuesBusTable,
} from "./model"
import { legendReferences, maxVisibleTotal, MAX_RADIUS_PX, MAX_WIDTH_PX } from "./glyphs"
import { MapPalette, type Basemap } from "./palette"
import { branchKeyOf, clear, click, lasso, parseBranch, type MapMode, type Selection } from "./selection"
import { TimeStrip } from "./time-strip"
import {
  ALL,
  axisOf,
  bucketStarts,
  formatSelection,
  frameIndex,
  frameTables,
  frameValues,
  parseSelection,
  requestFor,
  type Axis,
  type TimeSelection,
} from "./time"
import { MapToolbar } from "./toolbar"
import { basemapStyle } from "./use-basemap"
import { webgl2Available } from "./webgl"

type ClickHandler = NonNullable<MapboxOverlayProps["onClick"]>
type HoverHandler = NonNullable<MapboxOverlayProps["onHover"]>

/** A row deck.gl hands back from a pick: a glyph index for the pies/dots layers, an edge index for edges. */
interface PickedRow {
  i: number
}

interface HoverState {
  target: HoverTarget
  x: number
  y: number
}

/** The app's ground colour resolved to an actual rgb(), since a CSS custom
 * property read directly off :root comes back as the unresolved `oklch(...)`
 * source text rather than a colour maplibre's style parser accepts. */
function resolveThemeColor(varName: string): string {
  const probe = document.createElement("div")
  probe.style.backgroundColor = `var(${varName})`
  document.body.appendChild(probe)
  const color = getComputedStyle(probe).backgroundColor
  probe.remove()
  return color
}

// A pick on the "flows" layer (the arrow triangles drawn under the flow
// metric) is keyed by the same edge index as "edges" - hover and click treat
// it identically to a pick on the edge line itself. Pure, so it lives at
// module scope rather than being reallocated as a closure every render.
const NO_WEBGL2 =
  "The map needs WebGL2, which this browser has turned off. Restart the browser or enable graphics acceleration."

function isEdgeLayer(id: string | undefined): boolean {
  return id === "edges" || id === "flows"
}

/** The `{ component, name }` a channel's resolution points at when it's an active column source - null for a statistic, or any non-active resolution. */
function columnRefOf(res: ChannelResolution): { component: string; name: string } | null {
  if (res.state !== "active" || res.ref.kind !== "column") return null
  return { component: res.ref.component, name: res.ref.name }
}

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

/** A channel's binding identity - `off`/`locked`/`unknown` for a non-active
 * resolution, else the source it resolves to. Two resolutions compare equal
 * under this exactly when `useLastDefined` below should keep bridging a
 * fetch gap between them. Anything else (the channel turned off, or got
 * rebound to a different statistic or column) is a fresh binding, not a gap. */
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

export default function MapView({ networkId }: { networkId: string }) {
  const [carrier, setCarrier] = useTabField("carrier", "")
  const [mapState, setMapState] = useTabState("map", {
    selection: [] as string[],
    mode: "pan" as MapMode,
    hidden: [] as BranchKey[],
    // "" means unset, the default tracks the app theme until the user picks
    // one explicitly, at which point the real choice is persisted here.
    basemap: "" as Basemap | "",
    branch: "",
    hiddenCarriers: [] as string[],
    geometry: false,
  })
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
  const { data: version } = useVersion()
  const { data: geo, isLoading, error } = useMapGeo(networkId, carrier)
  const { data: metrics, error: metricsError } = useMapMetrics(networkId, carrier)
  const { data: sources, error: sourcesError } = useMapSources(networkId)
  const { colorFor, nameFor } = useCarrierColors(networkId)
  const isDark = useIsDark()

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

  const busColormap = parseColormap(buscmapField)
  const branchColormap = parseColormap(branchcmapField)
  const onBusColormap = useCallback((c: Colormap) => setBuscmapField(c), [setBuscmapField])
  const onBranchColormap = useCallback((c: Colormap) => setBranchcmapField(c), [setBranchcmapField])

  const hasResults = metrics?.has_results ?? false

  // All five channels - size, buscolor, width, branchcolor, flow - are
  // resolved, fetched and drawn.
  const grouped = pieApplicable(resolutions.size) && pie
  const mono = resolutions.size.state === "active" && !grouped
  const splitActive = split && splitApplicable(resolutions.size)

  const sizeColumn = columnRefOf(resolutions.size)
  const buscolorColumn = columnRefOf(resolutions.buscolor)
  const widthColumn = columnRefOf(resolutions.width)
  const branchcolorColumn = columnRefOf(resolutions.branchcolor)
  const flowColumn = columnRefOf(resolutions.flow)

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

  // An active column's own time-varying flag, distinct from the statistic
  // check above - drives whether that channel's values query keys off the
  // shared step/window at all (below) or stays on one static cache entry.
  const columnTimeVarying = (res: ChannelResolution): boolean =>
    res.state === "active" && res.ref.kind === "column" && res.entry.time_varying

  // Time strip mounts whenever any channel's resolution is time-varying
  // (chosen-not-resolved still counts, docking the strip locked). It locks
  // specifically when the driving choice needs a solve it doesn't have yet.
  const allResolutions = [resolutions.size, resolutions.buscolor, resolutions.width, resolutions.branchcolor, resolutions.flow]
  const timeVarying = anyTimeVarying(allResolutions)
  const locked = allResolutions.some((res) => res.state === "locked" && res.entry.time_varying)

  // The snapshot axis every time-varying query keys off. Fetched once and
  // cached forever, like useMapGeo - the axis itself never changes shape
  // mid-session.
  const snapshots = useMapSnapshots(networkId, timeVarying)
  const axis = useMemo(() => (snapshots.data ? axisOf(snapshots.data) : null), [snapshots.data])

  const [t, setT] = useTabField("t", "")
  // `committed` is the selection `t` encodes - ALL for an empty, unparsable
  // or (before the axis loads) unresolvable field. `live` tracks it while
  // scrubbing, following it whenever it changes (a fresh `t`, a new axis)
  // rather than only on mount.
  const committed = useMemo(() => (axis ? parseSelection(t, axis) : ALL), [t, axis])
  const [live, setLive] = useState<TimeSelection>(committed)
  useEffect(() => {
    setLive(committed)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [committed.step, committed.index])

  // A `networkId` change after mount clears `t` and resets `live` directly -
  // when `t` was already "" on both networks, `committed` stays ALL on both
  // and the effect above never fires, so a stale `live` (mid-scrub or
  // mid-play) would otherwise survive the switch. TimeStrip is keyed on
  // `networkId` below for the same reason: its own `playing` state must not
  // keep ticking onto the new axis.
  const prevNetworkId = useRef(networkId)
  useEffect(() => {
    if (prevNetworkId.current === networkId) return
    prevNetworkId.current = networkId
    setT("")
    setLive(ALL)
  }, [networkId, setT])

  const request = axis ? requestFor(live, axis) : { step: "all" as const, window: null }

  const { data: frames, error: framesError } = useMapFrames(networkId, carrier, request.step, request.window, framesEnabled)

  // Three fixed hooks - size, width, flow - each enabled only when its
  // channel resolves to an active column. Hooks stay unconditional, gating
  // happens through the `enabled` argument. A static column (its entry not
  // time-varying) always gets undefined/null in place of the shared
  // step/window, so its cache key stays put across every time-window shift
  // instead of refetching the same single row on every scroll/playback tick.
  const sizeValuesStep = columnTimeVarying(resolutions.size) ? request.step : undefined
  const sizeValuesWindow = columnTimeVarying(resolutions.size) ? request.window : null
  const { data: sizeValuesData, error: sizeValuesError } = useMapValues(
    networkId,
    sizeColumn?.component,
    sizeColumn?.name,
    sizeValuesStep,
    sizeValuesWindow,
    !!sizeColumn,
  )
  const buscolorValuesStep = columnTimeVarying(resolutions.buscolor) ? request.step : undefined
  const buscolorValuesWindow = columnTimeVarying(resolutions.buscolor) ? request.window : null
  const { data: buscolorValuesData, error: buscolorValuesError } = useMapValues(
    networkId,
    buscolorColumn?.component,
    buscolorColumn?.name,
    buscolorValuesStep,
    buscolorValuesWindow,
    !!buscolorColumn,
  )
  const widthValuesStep = columnTimeVarying(resolutions.width) ? request.step : undefined
  const widthValuesWindow = columnTimeVarying(resolutions.width) ? request.window : null
  const { data: widthValuesData, error: widthValuesError } = useMapValues(
    networkId,
    widthColumn?.component,
    widthColumn?.name,
    widthValuesStep,
    widthValuesWindow,
    !!widthColumn,
  )
  const branchcolorValuesStep = columnTimeVarying(resolutions.branchcolor) ? request.step : undefined
  const branchcolorValuesWindow = columnTimeVarying(resolutions.branchcolor) ? request.window : null
  const { data: branchcolorValuesData, error: branchcolorValuesError } = useMapValues(
    networkId,
    branchcolorColumn?.component,
    branchcolorColumn?.name,
    branchcolorValuesStep,
    branchcolorValuesWindow,
    !!branchcolorColumn,
  )
  const flowValuesStep = columnTimeVarying(resolutions.flow) ? request.step : undefined
  const flowValuesWindow = columnTimeVarying(resolutions.flow) ? request.window : null
  const { data: flowValuesData, error: flowValuesError } = useMapValues(
    networkId,
    flowColumn?.component,
    flowColumn?.name,
    flowValuesStep,
    flowValuesWindow,
    !!flowColumn,
  )

  // The bucket currently scrubbed to, in axis units - shared across every
  // payload's own `frameIndex` lookup below, since they all fetch at the
  // same step/window and therefore share one grid of bucket starts.
  const starts = useMemo(() => (axis ? bucketStarts(axis, live.step) : []), [axis, live.step])
  const current = starts[live.index]

  const selection: Selection = useMemo(() => new Set(mapState.selection), [mapState.selection])
  const hidden = useMemo(() => new Set(mapState.hidden), [mapState.hidden])
  const hiddenCarriers = useMemo(() => new Set(mapState.hiddenCarriers), [mapState.hiddenCarriers])
  const selectedBranch = useMemo(() => parseBranch(mapState.branch), [mapState.branch])
  const mode = mapState.mode
  // A non-empty location selection always wins the count - clicking or
  // lasso-selecting buses after an edge selection never clears `branch`, so
  // falling back to it once `selection` is non-empty would show a stale "1".
  const selectionCount = selection.size > 0 ? selection.size : selectedBranch ? 1 : 0
  const clearSelection = useCallback(() => setMapState({ selection: [], branch: "" }), [setMapState])

  // Locked, unknown and off channels produce undefined tables (plain
  // topology). An active statistic draws from the metrics payload when
  // static, one frame of the frames payload when time-varying - but the
  // frames payload only ever carries energy_balance/flow (see the comment
  // above), so a time-varying statistic under any other name resolves to no
  // table rather than silently drawing the wrong data. An active column
  // draws from its own values payload, one frame the same way. Each memo's
  // raw result runs through `useLastDefined` so a bucket the fetch for its
  // window hasn't landed yet keeps drawing the last table instead of
  // blanking the map mid-scrub.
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

  const glyphs = useMemo(
    () => (geo ? busGlyphs(geo, busTable, hiddenCarriers, { split: splitActive, grouped }) : []),
    [geo, busTable, hiddenCarriers, splitActive, grouped],
  )
  const branchVals = useMemo(() => (geo ? branchValues(geo, branchTable) : []), [geo, branchTable])
  // null when the flow channel is off - hover/inspector/layers all read the
  // null-ness to decide whether to draw or mention a flow at all, distinct
  // from a present-but-null per-edge value.
  const flowVals = useMemo(() => {
    if (resolutions.flow.state !== "active" || !geo) return null
    return branchValues(geo, flowTable)
  }, [resolutions.flow, geo, flowTable])
  // Hover-only view of branchVals: null when the width channel is off,
  // mirroring flowVals above, so hover never renders a bogus width dash for
  // an unbound channel. Layers/legend below still draw every edge at its
  // baseline width off the always-populated branchVals.
  const hoverBranchVals = useMemo(
    () => (resolutions.width.state === "active" ? branchVals : null),
    [resolutions.width, branchVals],
  )

  // By-value color, null-when-off like flowVals above - a bus's net signed
  // sum, an edge's own value, each run through its own colormap's domain.
  const busColorVals = useMemo(
    () => (resolutions.buscolor.state === "active" && geo ? busColorValues(geo, busColorTable) : null),
    [resolutions.buscolor, geo, busColorTable],
  )
  const branchColorVals = useMemo(
    () => (resolutions.branchcolor.state === "active" && geo ? branchValues(geo, branchColorTable) : null),
    [resolutions.branchcolor, geo, branchColorTable],
  )
  const busColorScale = useMemo(
    () => (busColorVals ? colorScale(busColorVals, busColormap) : null),
    [busColorVals, busColormap],
  )
  const branchColorScale = useMemo(
    () => (branchColorVals ? colorScale(branchColorVals, branchColormap) : null),
    [branchColorVals, branchColormap],
  )
  const busColorRgb = useMemo(
    () => (busColorVals && busColorScale ? busColorVals.map((v) => (v === null ? null : busColorScale.rgb(v))) : null),
    [busColorVals, busColorScale],
  )
  const edgeColorRgb = useMemo(
    () =>
      branchColorVals && branchColorScale
        ? branchColorVals.map((v) => (v === null ? null : branchColorScale.rgb(v)))
        : null,
    [branchColorVals, branchColorScale],
  )

  const noCoords = !!geo && geo.carriers.length > 0 && geo.locations.name.length === 0
  const hasGeometry = !!geo && geo.edges.geometry.some((g) => g !== null)

  const basemap: Basemap = mapState.basemap || (isDark ? "dark" : "light")
  const setBasemap = useCallback((b: Basemap) => setMapState({ basemap: b }), [setMapState])

  // Measuring the DOM is an effect, not a render computation. The lazy
  // initializer covers the first paint, the effect re-measures once the
  // `.dark` class the theme store toggles has actually landed.
  const [ground, setGround] = useState(() => resolveThemeColor("--canvas"))
  useEffect(() => {
    setGround(resolveThemeColor("--canvas"))
  }, [isDark])
  const urls = useMemo(
    () => ({ light: version?.map_style_url ?? "", dark: version?.map_style_url_dark ?? "" }),
    [version?.map_style_url, version?.map_style_url_dark],
  )
  const style = useMemo(() => basemapStyle(basemap, isDark, urls, ground), [basemap, isDark, urls, ground])

  const containerRef = useRef<HTMLDivElement>(null)
  /** The map + lasso surface, made focusable so Escape can be scoped to it. */
  const surfaceRef = useRef<HTMLDivElement>(null)
  const mapRef = useRef<MaplibreMap | null>(null)
  const overlayRef = useRef<MapboxOverlay | null>(null)
  const [mapReady, setMapReady] = useState(false)
  // Why the map could not be built at all: no WebGL2 in this browser, or a
  // constructor failure. Rendered in the map's place instead of escaping to
  // the shell's error boundary, which would take the whole tab with it.
  const [mapFailure, setMapFailure] = useState<string | null>(null)

  const [hover, setHover] = useState<HoverState | null>(null)
  const hoverCardRef = useRef<HTMLDivElement>(null)
  // The card anchors at pointer+12px, then flips to the other side of the
  // pointer along whichever axis would otherwise push it past the map
  // container's edge - measured against the card's actual rendered size, so
  // content-dependent height (a bus card's breakdown rows vs. an edge card's
  // fixed three lines) is accounted for rather than an assumed constant.
  const [cardOffset, setCardOffset] = useState<{ left: number; top: number }>({ left: 0, top: 0 })
  useLayoutEffect(() => {
    const container = containerRef.current
    const card = hoverCardRef.current
    if (!hover || !container || !card) return
    const containerWidth = container.clientWidth
    const containerHeight = container.clientHeight
    const left = hover.x + 12 + card.offsetWidth > containerWidth ? hover.x - 12 - card.offsetWidth : hover.x + 12
    const top = hover.y + 12 + card.offsetHeight > containerHeight ? hover.y - 12 - card.offsetHeight : hover.y + 12
    setCardOffset({ left: Math.max(0, left), top: Math.max(0, top) })
  }, [hover])
  const [zoom, setZoom] = useState(0)
  const [viewBounds, setViewBounds] = useState<[[number, number], [number, number]] | null>(null)
  const [query, setQuery] = useState("")
  const [lassoPoints, setLassoPoints] = useState<[number, number][]>([])
  const lassoDragging = useRef(false)
  const firstFit = useRef(false)

  // One map per mount. `version` gates creation since the style URLs it
  // carries are needed up front. If `version` changes identity later (e.g. an
  // admin settings save), this effect's cleanup removes the old map before
  // the body below builds a new one.
  useEffect(() => {
    if (!containerRef.current || !version) return
    if (!webgl2Available()) {
      setMapFailure(NO_WEBGL2)
      return
    }
    let map: MaplibreMap
    let overlay: MapboxOverlay
    try {
      map = new MaplibreMap({
        container: containerRef.current,
        style,
        attributionControl: { compact: true },
      })
      // Swallowed, an offline user still gets the network drawn on the ground
      // colour, tiles or no tiles.
      map.on("error", () => {})
      overlay = new MapboxOverlay({ interleaved: false, layers: [] })
      map.addControl(overlay)
    } catch (e) {
      setMapFailure(errorMessage(e))
      return
    }
    setMapFailure(null)
    mapRef.current = map
    overlayRef.current = overlay
    setMapReady(true)
    return () => {
      map.remove()
      mapRef.current = null
      overlayRef.current = null
      setMapReady(false)
      firstFit.current = false
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [version])

  // Style changes (basemap pick, theme change while untouched) reload the
  // base map in place, independent of the deck.gl overlay sitting above it.
  useEffect(() => {
    if (!mapReady || !mapRef.current) return
    mapRef.current.setStyle(style)
  }, [mapReady, style])

  useEffect(() => {
    if (!mapReady || !mapRef.current) return
    if (mode === "lasso") mapRef.current.dragPan.disable()
    else mapRef.current.dragPan.enable()
  }, [mode, mapReady])

  useEffect(() => {
    if (!mapReady || !containerRef.current) return
    const observer = new ResizeObserver(() => mapRef.current?.resize())
    observer.observe(containerRef.current)
    return () => observer.disconnect()
  }, [mapReady])

  // Zoom (for the pies' degrees-per-pixel) and the viewport's own bounds (for
  // `maxVisibleTotal`) both come off the live map, not a render computation.
  useEffect(() => {
    if (!mapReady || !mapRef.current) return
    const map = mapRef.current
    const syncZoom = () => setZoom(map.getZoom())
    const syncBounds = () => setViewBounds(map.getBounds().toArray() as [[number, number], [number, number]])
    map.on("move", syncZoom)
    map.on("moveend", syncBounds)
    syncZoom()
    syncBounds()
  }, [mapReady])

  const maxTotal = useMemo(
    () => maxVisibleTotal(glyphs.map((g) => ({ x: g.x, y: g.y, total: glyphSize(g) })), viewBounds),
    [glyphs, viewBounds],
  )
  // Edge width is a magnitude source - a signed value's width uses |value|
  // unconditionally, scaled against the largest magnitude in view. Shares
  // layers.ts's own maxAbs so the map and the legend's magnitude scale never
  // drift apart.
  const maxBranchValue = useMemo(() => maxAbs(branchVals), [branchVals])

  const layers = useMemo(
    () =>
      geo
        ? buildLayers({
            geo,
            glyphs,
            branchValues: branchVals,
            maxTotal,
            scale,
            zoom,
            selection,
            selectedBranch,
            hidden,
            dim: mode === "lasso",
            colorFor,
            isDark,
            split: splitActive,
            flowValues: flowVals,
            mono,
            busColorRgb,
            edgeColorRgb,
            pathGeometry: mapState.geometry,
          })
        : [],
    [
      geo,
      glyphs,
      branchVals,
      maxTotal,
      scale,
      zoom,
      selection,
      selectedBranch,
      hidden,
      mode,
      colorFor,
      isDark,
      splitActive,
      flowVals,
      mono,
      busColorRgb,
      edgeColorRgb,
      mapState.geometry,
    ],
  )

  const onMapHover = useCallback<HoverHandler>((info) => {
    if (!info.object) {
      setHover(null)
      return
    }
    const row = info.object as PickedRow
    if (info.layer?.id === "pies" || info.layer?.id === "dots") {
      setHover({ target: { kind: "bus", index: row.i }, x: info.x, y: info.y })
      return
    }
    if (isEdgeLayer(info.layer?.id)) {
      setHover({ target: { kind: "edge", index: row.i }, x: info.x, y: info.y })
      return
    }
    setHover(null)
  }, [])

  const onMapClick = useCallback<ClickHandler>(
    (info, event) => {
      if (mode !== "pan" || !geo) return
      const shift = (event.srcEvent as MouseEvent | undefined)?.shiftKey ?? false
      if (!info.object) {
        setMapState({ selection: [], branch: "" })
        return
      }
      const row = info.object as PickedRow
      if (isEdgeLayer(info.layer?.id)) {
        const branch = { component: geo.edges.component[row.i], name: geo.edges.name[row.i] }
        setMapState({ branch: branchKeyOf(branch), selection: [] })
        return
      }
      if (info.layer?.id === "pies" || info.layer?.id === "dots") {
        const glyph = glyphs[row.i]
        if (!glyph) return
        setMapState({ selection: [...click(selection, glyph.location, shift)] })
      }
    },
    [mode, geo, selection, glyphs, setMapState],
  )

  useEffect(() => {
    if (!mapReady || !overlayRef.current) return
    overlayRef.current.setProps({ layers, onHover: onMapHover, onClick: onMapClick })
  }, [mapReady, layers, onMapHover, onMapClick])

  const fit = useCallback(() => {
    if (!geo || !mapRef.current) return
    const b = bounds(geo)
    if (!b) return
    mapRef.current.fitBounds(b, { padding: 48, duration: 0 })
  }, [geo])

  useEffect(() => {
    if (geo && mapReady && !firstFit.current) {
      fit()
      firstFit.current = true
    }
  }, [geo, mapReady, fit])

  // A carrier switch (or any refetch) swaps `geo` for a payload with its own
  // index space. A hover card's `index` would otherwise point at whatever row
  // now sits at that position in the new payload, right or wrong.
  useEffect(() => {
    setHover(null)
  }, [geo])

  // Scoped to the map surface itself (focused on interaction below), not a
  // window listener. An Escape that closes the search popover's input, a
  // dialog elsewhere, or lands in another split-view MapView must not clear
  // this one's selection, only an Escape actually aimed at this map.
  const onSurfaceKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.key !== "Escape") return
    setMapState({ selection: [], branch: "" })
  }

  const focusSurface = () => surfaceRef.current?.focus()

  const screenPoint = (e: { clientX: number; clientY: number }): [number, number] => {
    const rect = containerRef.current!.getBoundingClientRect()
    return [e.clientX - rect.left, e.clientY - rect.top]
  }

  const onLassoDown = (e: React.PointerEvent<SVGSVGElement>) => {
    e.currentTarget.setPointerCapture(e.pointerId)
    lassoDragging.current = true
    setLassoPoints([screenPoint(e)])
  }

  const onLassoMove = (e: React.PointerEvent<SVGSVGElement>) => {
    if (!lassoDragging.current) return
    setLassoPoints((pts) => [...pts, screenPoint(e)])
  }

  /** A pointer lost mid-drag (touch scroll takeover, browser gesture), reset
   * the same as pointer-up, minus committing anything to the selection. */
  const onLassoCancel = () => {
    lassoDragging.current = false
    setLassoPoints([])
  }

  const onLassoUp = (e: React.PointerEvent<SVGSVGElement>) => {
    if (!lassoDragging.current || !mapRef.current || !geo) {
      lassoDragging.current = false
      setLassoPoints([])
      return
    }
    lassoDragging.current = false
    const map = mapRef.current
    const polygon: LngLat[] = lassoPoints.map(([x, y]) => {
      const ll = map.unproject([x, y])
      return [ll.lng, ll.lat]
    })
    setLassoPoints([])
    if (polygon.length < 3) return
    const hits = lassoHits(geo, polygon)
    setMapState({ selection: [...lasso(selection, hits, e.shiftKey)] })
  }

  const hits = useMemo(() => {
    if (!geo || !query.trim()) return []
    const q = query.trim().toLowerCase()
    const out: string[] = []
    for (const name of geo.locations.name) {
      if (!name.toLowerCase().includes(q)) continue
      out.push(name)
      if (out.length >= 8) break
    }
    return out
  }, [geo, query])

  const onSearchPick = useCallback(
    (loc: string) => {
      setMapState({ selection: [...click(clear(), loc, false)] })
      if (!geo || !mapRef.current) return
      const idx = geo.locations.name.indexOf(loc)
      if (idx < 0) return
      const map = mapRef.current
      map.flyTo({ center: [geo.locations.x[idx], geo.locations.y[idx]], zoom: Math.max(map.getZoom(), 7) })
    },
    [geo, setMapState],
  )

  const toggleHiddenLayer = useCallback(
    (key: BranchKey) => {
      const next = new Set(hidden)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      setMapState({ hidden: [...next] })
    },
    [hidden, setMapState],
  )

  // The catalog is the unit source - a locked or unresolved channel has no unit.
  const busUnit = channelUnit(resolutions.size)
  const branchUnit = channelUnit(resolutions.width)
  const flowUnit = channelUnit(resolutions.flow)

  const toggleHiddenCarrier = useCallback(
    (carrierId: string) => {
      const next = new Set(hiddenCarriers)
      if (next.has(carrierId)) next.delete(carrierId)
      else next.add(carrierId)
      setMapState({ hiddenCarriers: [...next] })
    },
    [hiddenCarriers, setMapState],
  )

  const legendTitle = channelLabel(resolutions.size) ?? ""
  // Carrier entries only make sense once the glyph is actually grouped by
  // carrier (an active statistic with pies on) - a mono or off size draws no
  // per-carrier breakdown to key a swatch list to.
  const legendEntries = useMemo(
    () =>
      grouped
        ? glyphCarriers(busTable).map((c) => ({
            carrier: c,
            name: nameFor(c),
            color: colorFor(c),
            hidden: hiddenCarriers.has(c),
          }))
        : [],
    [grouped, busTable, hiddenCarriers, nameFor, colorFor],
  )
  // The legend cell clamps the glyph scale to [0.5, 1], since a larger card
  // outgrows its fixed reference cell and below half scale the two reference
  // labels collide. The drawn sizes stay true to the map: capping the max
  // totals by (legendScale/scale)^2 picks reference values whose map-scale
  // radii fit the cell, since both encodings are sqrt-scaled.
  const legendScale = Math.min(Math.max(scale, 0.5), 1)
  const legendCap = (legendScale / scale) ** 2
  const legendRefs = useMemo(() => {
    const refs = legendReferences(
      maxTotal * legendCap,
      maxBranchValue * legendCap,
      MAX_RADIUS_PX * legendScale,
      MAX_WIDTH_PX * legendScale,
    )
    return {
      circles: resolutions.size.state === "active" ? refs.circles : [],
      line: resolutions.width.state === "active" ? refs.line : null,
    }
  }, [maxTotal, maxBranchValue, legendCap, legendScale, resolutions.size, resolutions.width])

  const colorbars = useMemo(() => {
    const bars: LegendColorbar[] = []
    if (resolutions.buscolor.state === "active" && busColorScale) {
      bars.push({
        label: channelLabel(resolutions.buscolor) ?? "",
        unit: channelUnit(resolutions.buscolor),
        min: busColorScale.min,
        max: busColorScale.max,
        gradient: busColorScale.gradient,
      })
    }
    if (resolutions.branchcolor.state === "active" && branchColorScale) {
      bars.push({
        label: channelLabel(resolutions.branchcolor) ?? "",
        unit: channelUnit(resolutions.branchcolor),
        min: branchColorScale.min,
        max: branchColorScale.max,
        gradient: branchColorScale.gradient,
      })
    }
    return bars
  }, [resolutions.buscolor, busColorScale, resolutions.branchcolor, branchColorScale])
  const hasLegendContent =
    legendEntries.length > 0 || legendRefs.circles.length > 0 || legendRefs.line !== null || colorbars.length > 0

  // A single location resolves to its bus, several to a set, an edge (only
  // once no location is selected - see the selectionCount comment above) to
  // its branch. Null when nothing is selected, which unmounts the panel.
  const inspectorTarget: InspectorTarget | null = useMemo(() => {
    if (!geo) return null
    if (selection.size === 1) {
      const [location] = selection
      const index = geo.locations.name.indexOf(location)
      return index >= 0 ? { kind: "bus", index } : null
    }
    if (selection.size > 1) return { kind: "set", locations: [...selection] }
    if (selectedBranch) {
      const index = geo.edges.name.findIndex(
        (name, i) => geo.edges.component[i] === selectedBranch.component && name === selectedBranch.name,
      )
      return index >= 0 ? { kind: "branch", index } : null
    }
    return null
  }, [geo, selection, selectedBranch])

  const onInspectorSelect = useCallback(
    (location: string) => setMapState({ selection: [...click(clear(), location, false)] }),
    [setMapState],
  )

  const onShowInTables = useCallback(
    (component: string, row: string) =>
      setTabState({ view: "tables", component, row, [`tables:${component}`]: { search: row, offset: 0 } }),
    [setTabState],
  )

  const firstError =
    error ??
    metricsError ??
    sourcesError ??
    snapshots.error ??
    framesError ??
    sizeValuesError ??
    buscolorValuesError ??
    widthValuesError ??
    branchcolorValuesError ??
    flowValuesError

  return (
    <div className="flex h-full w-full flex-col overflow-hidden">
      <MapToolbar
        carriers={geo?.carriers ?? []}
        carrier={carrier}
        onCarrier={setCarrier}
        sources={sources}
        resolutions={resolutions}
        onChannel={onChannel}
        pie={pie}
        onPie={onPie}
        split={split}
        onSplit={onSplit}
        scale={scale}
        onScale={(s) => setScaleField(String(s))}
        busColormap={busColormap}
        onBusColormap={onBusColormap}
        branchColormap={branchColormap}
        onBranchColormap={onBranchColormap}
        selectionCount={selectionCount}
        onClearSelection={clearSelection}
      />
      <div className="relative min-h-0 flex-1 overflow-hidden">
        <div
          ref={surfaceRef}
          tabIndex={-1}
          className="absolute inset-0 outline-none"
          onPointerDown={focusSurface}
          onKeyDown={onSurfaceKeyDown}
        >
          {/* maplibre's stylesheet forces position relative on its container,
              which beats the absolute class, so size it explicitly. */}
          <div ref={containerRef} className="h-full w-full" />

          {mapFailure && (
            <div className="absolute inset-0 z-overlay flex items-center justify-center bg-background p-6">
              <Alert variant="destructive" className="max-w-md">
                <AlertDescription className="flex flex-col items-start gap-3">
                  <span>{mapFailure}</span>
                  <Button variant="outline" size="sm" onClick={() => setTabState({ view: "tables" })}>
                    Show tables
                  </Button>
                </AlertDescription>
              </Alert>
            </div>
          )}

          {mode === "lasso" && (
            <svg
              className="absolute inset-0 h-full w-full cursor-crosshair touch-none"
              onPointerDown={onLassoDown}
              onPointerMove={onLassoMove}
              onPointerUp={onLassoUp}
              onPointerCancel={onLassoCancel}
            >
              {lassoPoints.length > 1 && (
                <polyline
                  points={lassoPoints.map(([x, y]) => `${x},${y}`).join(" ")}
                  className="fill-primary/15 stroke-primary"
                  strokeWidth={1.5}
                />
              )}
            </svg>
          )}
        </div>

        {noCoords && (
          <div className="absolute inset-0 z-overlay flex items-center justify-center bg-background text-sm text-muted-foreground">
            No buses with usable coordinates
          </div>
        )}

        {isLoading && (
          <div className="absolute inset-0 flex items-center justify-center bg-background/40">
            <Spinner delay={0} />
          </div>
        )}

        <div className="@container pointer-events-none absolute inset-0 z-10">
          {/* The column's inset caps the inspector card's height, so a long
              selection scrolls inside the card instead of growing past the map. */}
          <div className="absolute inset-y-2 right-2 flex flex-col items-end gap-2">
            {(firstError || (geo && geo.dropped > 0)) && (
              <div className="pointer-events-auto max-w-xs shrink-0">
                <Alert
                  variant={firstError ? "destructive" : "default"}
                  className="bg-popover shadow-sm ring-1 ring-foreground/10"
                >
                  <AlertDescription>
                    {firstError ? errorMessage(firstError) : `${geo!.dropped} buses without coordinates are not on the map`}
                  </AlertDescription>
                </Alert>
              </div>
            )}

            {geo && inspectorTarget && (
              <MapInspector
                target={inspectorTarget}
                geo={geo}
                metrics={metrics}
                busTable={busTable}
                flowVals={flowVals}
                split={splitActive}
                busUnit={busUnit}
                flowUnit={flowUnit}
                colorFor={colorFor}
                nameFor={nameFor}
                onSelect={onInspectorSelect}
                onClose={clearSelection}
                onShowInTables={onShowInTables}
              />
            )}
          </div>

          {geo && (
            <div className="pointer-events-auto">
              <MapPalette
                mode={mode}
                onMode={(m) => setMapState({ mode: m })}
                onFit={fit}
                search={{ query, onQuery: setQuery, hits, onPick: onSearchPick }}
                layers={{
                  keys: branchKeys(geo),
                  hidden,
                  onToggle: toggleHiddenLayer,
                  hasGeometry,
                  geometry: mapState.geometry,
                  onGeometry: (v) => setMapState({ geometry: v }),
                  basemap,
                  onBasemap: setBasemap,
                }}
              />
            </div>
          )}

          {geo && hasLegendContent && (
            <div className="pointer-events-auto">
              <MapLegend
                title={legendTitle}
                unit={busUnit}
                lineUnit={branchUnit}
                entries={legendEntries}
                onToggle={toggleHiddenCarrier}
                references={legendRefs}
                split={splitActive}
                maxRadiusPx={MAX_RADIUS_PX * legendScale}
                colorbars={colorbars}
              />
            </div>
          )}

          {hover && geo && (
            <MapHoverCard
              ref={hoverCardRef}
              target={hover.target}
              geo={geo}
              busTable={busTable}
              branchVals={hoverBranchVals}
              flowVals={flowVals}
              busUnit={busUnit}
              branchUnit={branchUnit}
              flowUnit={flowUnit}
              colorFor={colorFor}
              nameFor={nameFor}
              className="pointer-events-none"
              style={{ left: cardOffset.left, top: cardOffset.top }}
            />
          )}
        </div>
      </div>

      {timeVarying && (
        <TimeStrip
          key={networkId}
          axis={axis}
          value={live}
          onChange={setLive}
          onCommit={(s) => {
            if (!axis) return
            setLive(s)
            setT(formatSelection(s, axis))
          }}
          locked={locked}
        />
      )}
    </div>
  )
}
