/**
 * The map lens, one maplibre-gl basemap with a deck.gl overlay drawing one bus
 * carrier's locations and branches. Everything interactive (click, lasso,
 * search, popovers) is driven imperatively off the map and overlay refs, since
 * neither library is a React citizen. The pure pieces it calls into
 * (selection, geometry, layers) stay unit tested even though this file is not.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { Map as MaplibreMap } from "maplibre-gl"
import { MapboxOverlay, type MapboxOverlayProps } from "@deck.gl/mapbox"
import { Alert, AlertDescription } from "@/components/ui/alert"
import { Spinner } from "@/components/ui/spinner"
import { errorMessage } from "@/lib/api/client"
import { useMapGeo, useVersion } from "@/lib/api/queries"
import { useCarrierColors } from "@/lib/registry/carriers"
import { useIsDark } from "@/stores/theme"
import { useTabField, useTabState } from "@/stores/tab-context"
import { bounds, lassoHits, type LngLat } from "./geometry"
import { branchKeys, buildLayers, type BranchKey } from "./layers"
import { CarrierChip, SelectionChip } from "./chips"
import { MapPalette, type Basemap } from "./palette"
import { EdgePopover, LocationPopover } from "./popovers"
import { clear, click, lasso, type MapMode, type Selection } from "./selection"
import { basemapStyle } from "./use-basemap"

type Popover = { kind: "location" | "edge"; index: number; x: number; y: number }

type ClickHandler = NonNullable<MapboxOverlayProps["onClick"]>
type TooltipHandler = NonNullable<MapboxOverlayProps["getTooltip"]>

/** A row deck.gl hands back from a pick, from either the locations or edges layer. */
interface PickedRow {
  i: number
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

export default function MapView({ networkId }: { networkId: string }) {
  const [carrier, setCarrier] = useTabField("carrier", "")
  const [mapState, setMapState] = useTabState("map", {
    selection: [] as string[],
    mode: "pan" as MapMode,
    hidden: [] as BranchKey[],
    // "" means unset, the default tracks the app theme until the user picks
    // one explicitly, at which point the real choice is persisted here.
    basemap: "" as Basemap | "",
  })
  const { data: version } = useVersion()
  const { data: geo, isLoading, error } = useMapGeo(networkId, carrier)
  const { colorFor } = useCarrierColors(networkId)
  const isDark = useIsDark()

  const selection: Selection = useMemo(() => new Set(mapState.selection), [mapState.selection])
  const hidden = useMemo(() => new Set(mapState.hidden), [mapState.hidden])
  const mode = mapState.mode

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

  const [popover, setPopover] = useState<Popover | null>(null)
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

  const layers = useMemo(
    () =>
      geo
        ? buildLayers(geo, { selection, hidden, dim: mode === "lasso", colorFor, isDark })
        : [],
    [geo, selection, hidden, mode, colorFor, isDark],
  )

  const getTooltip = useCallback<TooltipHandler>(
    (info) => {
      if (!geo || !info.object) return null
      const row = info.object as PickedRow
      if (info.layer?.id === "locations") return `${geo.locations.name[row.i]} · ${geo.carrier ?? ""}`
      if (info.layer?.id === "edges") return geo.edges.name[row.i]
      return null
    },
    [geo],
  )

  const onMapClick = useCallback<ClickHandler>(
    (info, event) => {
      if (mode !== "pan" || !geo) return
      const shift = (event.srcEvent as MouseEvent | undefined)?.shiftKey ?? false
      if (!info.object) {
        setMapState({ selection: [] })
        setPopover(null)
        return
      }
      const row = info.object as PickedRow
      if (info.layer?.id === "edges") {
        setPopover({ kind: "edge", index: row.i, x: info.x, y: info.y })
        return
      }
      if (info.layer?.id === "locations") {
        const name = geo.locations.name[row.i]
        setMapState({ selection: [...click(selection, name, shift)] })
        setPopover({ kind: "location", index: row.i, x: info.x, y: info.y })
      }
    },
    [mode, geo, selection, setMapState],
  )

  useEffect(() => {
    if (!mapReady || !overlayRef.current) return
    overlayRef.current.setProps({ layers, getTooltip, onClick: onMapClick })
  }, [mapReady, layers, getTooltip, onMapClick])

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
  // index space. An open popover's `index` would otherwise point at whatever
  // row now sits at that position in the new payload, right or wrong.
  useEffect(() => {
    setPopover(null)
  }, [geo])

  // Scoped to the map surface itself (focused on interaction below), not a
  // window listener. An Escape that closes the search popover's input, a
  // dialog elsewhere, or lands in another split-view MapView must not clear
  // this one's selection, only an Escape actually aimed at this map.
  const onSurfaceKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.key !== "Escape") return
    setMapState({ selection: [] })
    setPopover(null)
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

  return (
    <div className="relative h-full w-full overflow-hidden">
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

      {isLoading && (
        <div className="absolute inset-0 flex items-center justify-center bg-background/40">
          <Spinner delay={0} />
        </div>
      )}

      <div className="@container pointer-events-none absolute inset-0 z-10">
        {geo && (
          <div className="pointer-events-auto absolute top-2 left-2 flex items-center gap-2">
            <CarrierChip carriers={geo.carriers} value={geo.carrier ?? ""} onChange={setCarrier} />
            <SelectionChip count={selection.size} onClear={() => setMapState({ selection: [] })} />
          </div>
        )}

        {(error || (geo && geo.dropped > 0)) && (
          <div className="pointer-events-auto absolute top-2 right-2 max-w-xs">
            <Alert variant={error ? "destructive" : "default"} className="bg-popover shadow-sm ring-1 ring-foreground/10">
              <AlertDescription>
                {error ? errorMessage(error) : `${geo!.dropped} buses without coordinates are not on the map`}
              </AlertDescription>
            </Alert>
          </div>
        )}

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

        {popover && geo && popover.kind === "location" && (
          <LocationPopover
            geo={geo}
            index={popover.index}
            onClose={() => setPopover(null)}
            className="pointer-events-auto"
            style={{ left: popover.x + 12, top: popover.y + 12 }}
          />
        )}
        {popover && geo && popover.kind === "edge" && (
          <EdgePopover
            geo={geo}
            index={popover.index}
            onClose={() => setPopover(null)}
            className="pointer-events-auto"
            style={{ left: popover.x + 12, top: popover.y + 12 }}
          />
        )}
      </div>
    </div>
  )
}
