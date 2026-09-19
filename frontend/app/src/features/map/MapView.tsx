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
import { Spinner } from "@/components/ui/spinner"
import { errorMessage, type MapHorizon } from "@/lib/api/client"
import { type FramesWindow, useMapFrames, useMapGeo, useMapMetrics, useVersion } from "@/lib/api/queries"
import { useCarrierColors } from "@/lib/registry/carriers"
import { useIsDark } from "@/stores/theme"
import { useSetTabState, useTabField, useTabState } from "@/stores/tab-context"
import { bounds, lassoHits, type LngLat } from "./geometry"
import { branchKeys, buildLayers, type BranchKey } from "./layers"
import { MapHoverCard, type HoverTarget } from "./hover"
import { MapInspector, type InspectorTarget } from "./inspector"
import { MapLegend } from "./legend"
import {
  BRANCH_METRICS,
  BUS_METRICS,
  branchValues,
  busGlyphs,
  glyphCarriers,
  glyphSize,
  isTimeVarying,
  metricsBranchTable,
  metricsBusTable,
  resolveMetrics,
  type BranchMetric,
  type BusMetric,
} from "./model"
import { legendReferences, maxVisibleTotal, MAX_RADIUS_PX, MAX_WIDTH_PX } from "./glyphs"
import { MapPalette, type Basemap } from "./palette"
import { branchKeyOf, clear, click, lasso, parseBranch, type MapMode, type Selection } from "./selection"
import { TimeStrip } from "./time-strip"
import {
  aggregateFrames,
  formatRange,
  horizonSpan,
  parseRange,
  pickStep,
  stepIndices,
  windowFor,
  type Range,
  type Step,
} from "./time"
import { MapToolbar } from "./toolbar"
import { basemapStyle } from "./use-basemap"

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
function isEdgeLayer(id: string | undefined): boolean {
  return id === "edges" || id === "flows"
}

interface TimeQuery {
  step: Step | undefined
  window: FramesWindow | null
  range: Range
}

/**
 * The next frames request's step and window, and the range currently in
 * view - all derived purely from `t` and the horizon. The width that drives
 * `pickStep` is taken from a first parse at the finest possible step ("h" for
 * a datetime axis, "snapshot" otherwise), never from a range already widened
 * by a previously chosen step, so a deep link's step is picked once instead
 * of cascading through intermediate widenings across renders. A whole-horizon
 * range collapses to step undefined / window null, the same key as the very
 * first request, so it never refetches. A step matching the server's
 * whole-horizon default, with no window narrowing, also stays on that entry
 * - comparing against the currently displayed payload's own step instead
 * would flip-flop between two cache keys forever on a range whose step sits
 * strictly between the two.
 */
function deriveTimeQuery(t: string, horizon: MapHorizon, datetime: boolean): TimeQuery {
  const finest: Step = datetime ? "h" : "snapshot"
  const raw = parseRange(t, horizon, datetime, finest)
  if (formatRange(raw, horizon, datetime) === "") return { step: undefined, window: null, range: raw }

  const step = pickStep(raw.end - raw.start, datetime)
  const range = parseRange(t, horizon, datetime, step)
  const window = windowFor(range, step, horizon)
  const defaultStep = pickStep(horizonSpan(horizon, datetime), datetime)
  const staysOnCache = step === defaultStep && window === null
  return { step: staysOnCache ? undefined : step, window, range }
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
  })
  const [busesField] = useTabField("buses", "optimal_capacity")
  const [branchesField] = useTabField("branches", "optimal_capacity")
  const [scaleField, setScaleField] = useTabField("scale", "")
  const setTabState = useSetTabState()
  const { data: version } = useVersion()
  const { data: geo, isLoading, error } = useMapGeo(networkId, carrier)
  const { data: metrics, error: metricsError } = useMapMetrics(networkId, carrier)
  const { colorFor, nameFor } = useCarrierColors(networkId)
  const isDark = useIsDark()

  // An unrecognised or unset value falls back to the preset default so glyphs
  // still render meanwhile.
  const buses: BusMetric = BUS_METRICS.some((m) => m.id === busesField) ? (busesField as BusMetric) : "optimal_capacity"
  const branches: BranchMetric = BRANCH_METRICS.some((m) => m.id === branchesField)
    ? (branchesField as BranchMetric)
    : "optimal_capacity"
  const scale = Number(scaleField) || 1
  const resolved = useMemo(() => resolveMetrics(metrics, buses, branches), [metrics, buses, branches])
  const onMetrics = useCallback(
    (patch: { preset?: string; buses?: BusMetric; branches?: BranchMetric }) => setTabState(patch),
    [setTabState],
  )

  // Based on the chosen metrics, not the resolved ones - a network with no
  // results still shows the docked time strip (locked) once Balance is
  // picked, rather than silently reverting to the static preset's layout.
  const timeVarying = isTimeVarying(buses) || isTimeVarying(branches)
  const split = resolved.bus.metric === "energy_balance"
  const flows = resolved.branch.metric === "flow"
  const hasResults = metrics?.has_results ?? false

  const [t, setT] = useTabField("t", "")
  // The first frames request always asks for the whole horizon (no step, no
  // window) since the horizon itself is unknown until a payload arrives.
  // Once it does, the effect below syncs in the step and window that
  // `deriveTimeQuery` computes from `t` and the now-known horizon.
  const [framesStep, setFramesStep] = useState<Step | undefined>(undefined)
  const [framesWindow, setFramesWindow] = useState<FramesWindow | null>(null)
  const framesEnabled = timeVarying && hasResults
  const {
    data: frames,
    error: framesError,
    isFetching: framesFetching,
  } = useMapFrames(networkId, carrier, framesStep, framesWindow, framesEnabled)

  const timeQuery = useMemo(
    () => (frames?.horizon ? deriveTimeQuery(t, frames.horizon, frames.datetime) : null),
    [frames, t],
  )
  const range = timeQuery?.range ?? null

  // Syncs the derived step and window into the request state so the next
  // render's fetch picks them up - keepPreviousData keeps the current frames
  // drawn meanwhile, so this never blanks the map.
  useEffect(() => {
    setFramesStep(timeQuery?.step)
    setFramesWindow(timeQuery?.window ?? null)
  }, [timeQuery])

  const onTimeRange = useCallback(
    (r: Range) => {
      if (!frames?.horizon) return
      setT(formatRange(r, frames.horizon, frames.datetime))
    },
    [frames, setT],
  )

  const frameIndices = useMemo(() => {
    if (!frames?.horizon || !range) return []
    return stepIndices(frames.steps, range, frames.horizon, frames.datetime)
  }, [frames, range])

  const aggregated = useMemo(() => (frames ? aggregateFrames(frames, frameIndices) : undefined), [frames, frameIndices])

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

  const busTable = useMemo(() => {
    if (isTimeVarying(resolved.bus.metric)) return aggregated?.buses
    return metrics ? metricsBusTable(metrics, resolved.bus.metric) : undefined
  }, [resolved.bus.metric, aggregated, metrics])
  const branchTable = useMemo(() => {
    if (isTimeVarying(resolved.branch.metric)) return aggregated?.branches
    return metrics ? metricsBranchTable(metrics, resolved.branch.metric) : undefined
  }, [resolved.branch.metric, aggregated, metrics])
  const glyphs = useMemo(
    () => (geo ? busGlyphs(geo, busTable, hiddenCarriers, split) : []),
    [geo, busTable, hiddenCarriers, split],
  )
  const branchVals = useMemo(() => (geo ? branchValues(geo, branchTable) : []), [geo, branchTable])

  const noCoords = !!geo && geo.carriers.length > 0 && geo.locations.name.length === 0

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
    const map = new MaplibreMap({
      container: containerRef.current,
      style,
      attributionControl: { compact: true },
    })
    // Swallowed, an offline user still gets the network drawn on the ground
    // colour, tiles or no tiles.
    map.on("error", () => {})
    const overlay = new MapboxOverlay({ interleaved: false, layers: [] })
    map.addControl(overlay)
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
  const maxBranchValue = useMemo(() => {
    const values = flows ? branchVals.map((v) => (v === null ? null : Math.abs(v))) : branchVals
    return values.reduce((max: number, v) => (v !== null && v > max ? v : max), 0)
  }, [branchVals, flows])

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
            split,
            flows,
          })
        : [],
    [geo, glyphs, branchVals, maxTotal, scale, zoom, selection, selectedBranch, hidden, mode, colorFor, isDark, split, flows],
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

  // energy_balance and flow have no entry in the static metrics units map -
  // their unit comes off the frames payload instead, "MWh" and "MW" as the
  // documented fallbacks for a frames response not loaded yet.
  const busUnit = split ? (frames?.units.energy_balance ?? "MWh") : (metrics?.units[resolved.bus.metric] ?? "MW")
  const branchUnit = flows ? "MW" : (metrics?.units[resolved.branch.metric] ?? busUnit)

  const hoverUnit = hover?.target.kind === "edge" ? branchUnit : busUnit

  const toggleHiddenCarrier = useCallback(
    (carrierId: string) => {
      const next = new Set(hiddenCarriers)
      if (next.has(carrierId)) next.delete(carrierId)
      else next.add(carrierId)
      setMapState({ hiddenCarriers: [...next] })
    },
    [hiddenCarriers, setMapState],
  )

  const busMetricLabel = BUS_METRICS.find((m) => m.id === buses)?.label ?? buses
  const legendTitle = split
    ? "Energy balance"
    : resolved.bus.fallback
      ? `${busMetricLabel} (showing installed capacity)`
      : busMetricLabel
  const legendEntries = useMemo(
    () =>
      glyphCarriers(busTable).map((c) => ({
        carrier: c,
        name: nameFor(c),
        color: colorFor(c),
        hidden: hiddenCarriers.has(c),
      })),
    [busTable, hiddenCarriers, nameFor, colorFor],
  )
  // The legend cell clamps the glyph scale to [0.5, 1], since a larger card
  // outgrows its fixed reference cell and below half scale the two reference
  // labels collide. The drawn sizes stay true to the map: capping the max
  // totals by (legendScale/scale)^2 picks reference values whose map-scale
  // radii fit the cell, since both encodings are sqrt-scaled.
  const legendScale = Math.min(Math.max(scale, 0.5), 1)
  const legendCap = (legendScale / scale) ** 2
  const legendRefs = useMemo(
    () =>
      legendReferences(
        maxTotal * legendCap,
        maxBranchValue * legendCap,
        MAX_RADIUS_PX * legendScale,
        MAX_WIDTH_PX * legendScale,
      ),
    [maxTotal, maxBranchValue, legendCap, legendScale],
  )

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

  const inspectorUnit = inspectorTarget?.kind === "branch" ? branchUnit : busUnit

  const onInspectorSelect = useCallback(
    (location: string) => setMapState({ selection: [...click(clear(), location, false)] }),
    [setMapState],
  )

  const onShowInTables = useCallback(
    (component: string, row: string) =>
      setTabState({ view: "tables", component, row, [`tables:${component}`]: { search: row, offset: 0 } }),
    [setTabState],
  )

  return (
    <div className="flex h-full w-full flex-col overflow-hidden">
      <MapToolbar
        carriers={geo?.carriers ?? []}
        carrier={carrier}
        onCarrier={setCarrier}
        buses={buses}
        branches={branches}
        onMetrics={onMetrics}
        resolved={resolved}
        hasResults={hasResults}
        scale={scale}
        onScale={(s) => setScaleField(String(s))}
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
          <div className="absolute inset-0 z-[5] flex items-center justify-center bg-background text-sm text-muted-foreground">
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
            {(error || metricsError || framesError || (geo && geo.dropped > 0)) && (
              <div className="pointer-events-auto max-w-xs shrink-0">
                <Alert
                  variant={error || metricsError || framesError ? "destructive" : "default"}
                  className="bg-popover shadow-sm ring-1 ring-foreground/10"
                >
                  <AlertDescription>
                    {error
                      ? errorMessage(error)
                      : metricsError
                        ? errorMessage(metricsError)
                        : framesError
                          ? errorMessage(framesError)
                          : `${geo!.dropped} buses without coordinates are not on the map`}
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
                branchVals={branchVals}
                flows={flows}
                split={split}
                unit={inspectorUnit}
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
                  basemap,
                  onBasemap: setBasemap,
                }}
              />
            </div>
          )}

          {geo && (
            <div className="pointer-events-auto">
              <MapLegend
                title={legendTitle}
                unit={busUnit}
                lineUnit={branchUnit}
                entries={legendEntries}
                onToggle={toggleHiddenCarrier}
                references={legendRefs}
                split={split}
                maxRadiusPx={MAX_RADIUS_PX * legendScale}
              />
            </div>
          )}

          {hover && geo && (
            <MapHoverCard
              ref={hoverCardRef}
              target={hover.target}
              geo={geo}
              busTable={busTable}
              branchVals={branchVals}
              flows={flows}
              unit={hoverUnit}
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
          horizon={frames?.horizon ?? null}
          datetime={frames?.datetime ?? true}
          step={framesStep ?? frames?.step ?? "snapshot"}
          range={range}
          onRange={onTimeRange}
          locked={!hasResults}
          loading={framesFetching}
        />
      )}
    </div>
  )
}
