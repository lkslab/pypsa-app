/** The imperative maplibre-gl and deck.gl lifecycle, kept as refs and effects since neither library is React-aware. */
import { useCallback, useEffect, useRef, useState, type RefObject } from "react"
import type { PickingInfo } from "@deck.gl/core"
import { MapboxOverlay } from "@deck.gl/mapbox"
import { Map as MaplibreMap, setWorkerUrl } from "maplibre-gl"
import maplibreWorkerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url"
import type { BasemapStyle } from "./basemap"
import type { Bounds, LngLat, Viewport } from "./scene"
import { webgl2Available } from "./webgl"

const NO_WEBGL2 = "Restart the browser or enable graphics acceleration to turn WebGL2 back on."

/** The camera after a move: centre to 3 decimals, zoom to 1, plus the visible bounds. */
interface MapView {
  viewport: Viewport
  bounds: Bounds
}

/**
 * maplibre 6 dropped `Map.transform`, which deck's interleaved overlay still reads every frame; without it each
 * draw throws and no layer paints. The painter holds the same transform the frame renders with.
 */
export function exposeTransform(map: MaplibreMap) {
  if ("transform" in map) return
  Object.defineProperty(map, "transform", {
    configurable: true,
    get: () => (map as unknown as { painter: { transform: unknown } }).painter.transform,
  })
}

export interface MapHost {
  containerRef: RefObject<HTMLDivElement | null>
  mapRef: RefObject<MaplibreMap | null>
  overlayRef: RefObject<MapboxOverlay | null>
  ready: boolean
  /** Why no map could be built (no WebGL2, or a constructor throw), shown in its place so it never reaches the error boundary. */
  failure: string | null
  /** Bumps per created map; deck layers built for an earlier one are dead in the new WebGL context. */
  generation: number
  /** Quantized to 0.1, at most one update per animation frame. */
  zoom: number
  /** Null until the map has moved once (a fit or jump counts). While a first fit is pending, moves before it stay unpublished. */
  view: MapView | null
  /** The first symbol layer of the loaded style when interleaved, else null. */
  beforeId: string | null
  /** Whether hover reports every pick under the cursor, read once at creation. */
  multiPick: boolean
  /** Every deck pick within 2px of the point, topmost first; empty without an overlay. */
  pickAll(x: number, y: number): PickingInfo[]
  /** False from a style or layer change until maplibre's next `idle`. */
  idle: boolean
  /** Mark the map busy until its next `idle`. */
  awaitIdle(): void
  fit(): void
  flyTo(center: LngLat, zoom?: number): void
}

const FIT_PADDING_PX = 48

const round = (v: number, decimals: number): number => {
  const f = 10 ** decimals
  return Math.round(v * f) / f
}

export function useMapHost(args: {
  style: BasemapStyle
  mode: "pan" | "lasso" // lasso disables dragPan
  fitBounds: Bounds | null
  firstFit: boolean // off while the caller restores a viewport of its own
  interleaved?: boolean // read once at creation
  multiPick?: boolean // read once at creation
}): MapHost {
  const { style, mode, fitBounds, firstFit } = args
  const containerRef = useRef<HTMLDivElement>(null)
  const mapRef = useRef<MaplibreMap | null>(null)
  const overlayRef = useRef<MapboxOverlay | null>(null)
  const [ready, setReady] = useState(false)
  const [failure, setFailure] = useState<string | null>(null)
  const [generation, setGeneration] = useState(0)
  const [zoom, setZoom] = useState(0)
  const [view, setView] = useState<MapView | null>(null)
  const [beforeId, setBeforeId] = useState<string | null>(null)
  const [idle, setIdle] = useState(false)
  // Only the newest wait may report idle, so an older change cannot mark a pending newer one done.
  const idleToken = useRef(0)
  const fitted = useRef(false)
  // Read by the once-per-map moveend listener.
  const firstFitWanted = useRef(firstFit)
  firstFitWanted.current = firstFit
  // Read by the once-per-mount creation effect, a style change reloads in place instead.
  const styleRef = useRef(style)
  styleRef.current = style
  const interleavedRef = useRef(args.interleaved ?? false)
  const multiPickRef = useRef(args.multiPick ?? false)

  useEffect(() => {
    if (!containerRef.current) return
    if (!webgl2Available()) {
      setFailure(NO_WEBGL2)
      return
    }
    // Vite cannot see maplibre's runtime worker path, so the ?worker&url import is what ships the file.
    setWorkerUrl(maplibreWorkerUrl)
    let map: MaplibreMap | null = null
    let overlay: MapboxOverlay
    try {
      map = new MaplibreMap({
        container: containerRef.current,
        style: styleRef.current,
        attributionControl: { compact: true },
      })
      // Swallowed so an offline user still gets the network on the ground colour.
      map.on("error", () => {})
      overlay = new MapboxOverlay({
        interleaved: interleavedRef.current,
        layers: [],
      })
      exposeTransform(map)
      map.addControl(overlay)
    } catch (error: unknown) {
      console.error("Failed to build the map", error)
      try {
        map?.remove()
      } catch {
        // A half-built map may throw on teardown too.
      }
      setFailure(NO_WEBGL2)
      return
    }
    setFailure(null)
    mapRef.current = map
    overlayRef.current = overlay
    fitted.current = false
    setReady(true)
    setGeneration((g) => g + 1)
    const built = map
    return () => {
      built.remove()
      mapRef.current = null
      overlayRef.current = null
      setReady(false)
      setIdle(false)
    }
  }, [])

  const awaitIdle = useCallback(() => {
    const map = mapRef.current
    if (!map) return
    const token = ++idleToken.current
    setIdle(false)
    map.once("idle", () => {
      if (token === idleToken.current) setIdle(true)
    })
    // A deck-only change repaints nothing in maplibre, so idle would never fire without this.
    map.triggerRepaint()
  }, [])

  // Style changes (basemap pick, theme change while untouched) reload the
  // base map in place, independent of the deck.gl overlay sitting above it.
  useEffect(() => {
    if (!ready || !mapRef.current) return
    // Deck must never get an id the new style lacks, so it waits for the next style.load.
    setBeforeId(null)
    // A diffed update never fires style.load, which is the only place beforeId is resolved again.
    mapRef.current.setStyle(style, interleavedRef.current ? { diff: false } : undefined)
    awaitIdle()
  }, [ready, style, awaitIdle])

  // Interleaved deck layers sit under the labels: the first symbol layer after the last geometry layer, so no
  // road or border paints over them (a dark style has water labels below its roads). `none` has no symbols.
  useEffect(() => {
    if (!ready || !mapRef.current || !interleavedRef.current) return
    const map = mapRef.current
    const resolve = () => {
      const layers = map.getStyle().layers
      const lastGeometry = layers.findLastIndex((l) => l.type !== "symbol")
      setBeforeId(layers.slice(lastGeometry + 1).find((l) => l.type === "symbol")?.id ?? null)
    }
    map.on("style.load", resolve)
    if (map.isStyleLoaded()) resolve()
    return () => {
      map.off("style.load", resolve)
    }
  }, [ready])

  // The style's own load can follow the first idle, so each load starts a new wait.
  useEffect(() => {
    if (!ready || !mapRef.current) return
    const map = mapRef.current
    map.on("style.load", awaitIdle)
    return () => {
      map.off("style.load", awaitIdle)
    }
  }, [ready, awaitIdle])

  useEffect(() => {
    if (!ready || !mapRef.current) return
    if (mode === "lasso") mapRef.current.dragPan.disable()
    else mapRef.current.dragPan.enable()
  }, [mode, ready])

  useEffect(() => {
    if (!ready || !containerRef.current) return
    const observer = new ResizeObserver(() => {
      mapRef.current?.resize()
      // A map born at 0x0 skipped its first fit; do it now it has a size.
      firstFitRef.current()
    })
    observer.observe(containerRef.current)
    return () => observer.disconnect()
  }, [ready])

  // Quantized and frame-throttled, since maplibre fires move per gesture frame and a raw zoom would rebuild the glyph polygons each time.
  useEffect(() => {
    if (!ready || !mapRef.current) return
    const map = mapRef.current
    const quantizedZoom = () => round(map.getZoom(), 1)
    let frame: number | null = null
    const syncZoom = () => {
      if (frame !== null) return
      frame = requestAnimationFrame(() => {
        frame = null
        setZoom(quantizedZoom())
      })
    }
    const syncView = () => {
      // Before the first fit the camera is maplibre's default (a resize ends in moveend too); publishing it
      // would hand the caller a viewport of its own and cancel the fit.
      if (firstFitWanted.current && !fitted.current) return
      const c = map.getCenter()
      const [[west, south], [east, north]] = map.getBounds().toArray()
      setView({
        viewport: {
          center: [round(c.lng, 3), round(c.lat, 3)],
          zoom: quantizedZoom(),
        },
        bounds: { west, south, east, north },
      })
    }
    map.on("move", syncZoom)
    map.on("moveend", syncView)
    setZoom(quantizedZoom())
    return () => {
      if (frame !== null) cancelAnimationFrame(frame)
      map.off("move", syncZoom)
      map.off("moveend", syncView)
    }
  }, [ready])

  const fit = useCallback(() => {
    if (!fitBounds || !mapRef.current) return
    const { west, south, east, north } = fitBounds
    mapRef.current.fitBounds(
      [
        [west, south],
        [east, north],
      ],
      { padding: FIT_PADDING_PX, duration: 0 },
    )
  }, [fitBounds])

  const flyTo = useCallback((center: LngLat, zoom?: number) => {
    mapRef.current?.flyTo({
      center: [center[0], center[1]],
      ...(zoom === undefined ? {} : { zoom }),
    })
  }, [])

  const pickAll = useCallback(
    (x: number, y: number): PickingInfo[] =>
      overlayRef.current?.pickMultipleObjects({ x, y, radius: 2 }) ?? [],
    [],
  )

  // A map fitted while its pane is 0x0 gets a world-zoom camera that `resize()` never corrects.
  const firstFitIfSized = useCallback(() => {
    const el = containerRef.current
    if (!firstFit || !fitBounds || !ready || fitted.current || !el) return
    if (el.clientWidth === 0 || el.clientHeight === 0) return
    // Sync maplibre's transform to the container size so fitBounds sees the real viewport.
    mapRef.current?.resize()
    // Flagged before the fit so its own moveend is the first view published.
    fitted.current = true
    fit()
  }, [firstFit, fitBounds, ready, fit])
  const firstFitRef = useRef(firstFitIfSized)
  firstFitRef.current = firstFitIfSized

  useEffect(() => {
    firstFitIfSized()
  }, [firstFitIfSized])

  return {
    containerRef,
    mapRef,
    overlayRef,
    ready,
    failure,
    generation,
    zoom,
    view,
    beforeId,
    multiPick: multiPickRef.current,
    pickAll,
    idle,
    awaitIdle,
    fit,
    flyTo,
  }
}
