/**
 * The map lens' imperative maplibre-gl + deck.gl lifecycle: one map and
 * overlay per mount, style swaps, the lasso mode's drag-pan toggle, resize,
 * the zoom and viewport bounds it publishes back to render code, and the
 * first fit-to-bounds once data and the map are both ready. Neither library
 * is a React citizen, so this stays a set of refs and effects rather than
 * derived state.
 */
import { useCallback, useEffect, useRef, useState, type RefObject } from "react"
import type { Layer } from "@deck.gl/core"
import { MapboxOverlay, type MapboxOverlayProps } from "@deck.gl/mapbox"
import { Map as MaplibreMap } from "maplibre-gl"
import { errorMessage, type MapGeoResponse, type VersionResponse } from "@/lib/api/client"
import { bounds } from "./geometry"
import type { MapMode } from "./selection"
import type { StyleSpecification } from "./use-basemap"
import { webgl2Available } from "./webgl"

const NO_WEBGL2 =
  "The map needs WebGL2, which this browser has turned off. Restart the browser or enable graphics acceleration."

export type ClickHandler = NonNullable<MapboxOverlayProps["onClick"]>
export type HoverHandler = NonNullable<MapboxOverlayProps["onHover"]>

export interface Maplibre {
  containerRef: RefObject<HTMLDivElement | null>
  mapRef: RefObject<MaplibreMap | null>
  overlayRef: RefObject<MapboxOverlay | null> // read by useOverlayProps only
  mapReady: boolean
  // Why the map could not be built at all: no WebGL2 in this browser, or a
  // constructor failure. The lens renders it in the map's place instead of
  // letting it escape to the shell's error boundary, which would take the
  // whole tab with it.
  failure: string | null
  mapGeneration: number // bumps per created map; layers built for an earlier one are dead in the new WebGL context
  zoom: number
  viewBounds: [[number, number], [number, number]] | null
  fit(): void
}

export function useMaplibre(args: {
  version: VersionResponse | undefined // gates creation, a new identity recreates the map
  style: string | StyleSpecification
  mode: MapMode // lasso disables dragPan
  geo: MapGeoResponse | undefined // first-fit target
}): Maplibre {
  const { version, style, mode, geo } = args
  const containerRef = useRef<HTMLDivElement>(null)
  const mapRef = useRef<MaplibreMap | null>(null)
  const overlayRef = useRef<MapboxOverlay | null>(null)
  const [mapReady, setMapReady] = useState(false)
  const [failure, setFailure] = useState<string | null>(null)
  const [mapGeneration, setMapGeneration] = useState(0)
  const [zoom, setZoom] = useState(0)
  const [viewBounds, setViewBounds] = useState<[[number, number], [number, number]] | null>(null)
  const fittedGeneration = useRef(0) // the map generation the first fit ran for
  // Read by the creation effect below, which intentionally excludes `style`
  // from its own deps (a style change reloads in place via the next effect
  // rather than recreating the map) - kept current every render so the
  // effect still opens with whatever style is live if `version` changes.
  const styleRef = useRef(style)
  styleRef.current = style

  // One map per mount. `version` gates creation since the style URLs it
  // carries are needed up front. If `version` changes identity later (e.g. an
  // admin settings save), this effect's cleanup removes the old map before
  // the body below builds a new one.
  useEffect(() => {
    if (!containerRef.current || !version) return
    if (!webgl2Available()) {
      setFailure(NO_WEBGL2)
      return
    }
    let map: MaplibreMap
    let overlay: MapboxOverlay
    try {
      map = new MaplibreMap({
        container: containerRef.current,
        style: styleRef.current,
        attributionControl: { compact: true },
      })
      // Swallowed, an offline user still gets the network drawn on the ground
      // colour, tiles or no tiles.
      map.on("error", () => {})
      overlay = new MapboxOverlay({ interleaved: false, layers: [] })
      map.addControl(overlay)
    } catch (e) {
      setFailure(errorMessage(e))
      return
    }
    setFailure(null)
    mapRef.current = map
    overlayRef.current = overlay
    setMapReady(true)
    setMapGeneration((g) => g + 1)
    return () => {
      map.remove()
      mapRef.current = null
      overlayRef.current = null
      setMapReady(false)
    }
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
    const observer = new ResizeObserver(() => {
      mapRef.current?.resize()
      // A map born at 0x0 skipped its first fit; do it now it has a size.
      firstFitRef.current()
    })
    observer.observe(containerRef.current)
    return () => observer.disconnect()
  }, [mapReady])

  // Zoom (for the pies' degrees-per-pixel) and the viewport's own bounds (for
  // `maxVisibleTotal`) both come off the live map, not a render computation.
  // Zoom is published quantized to 0.1 and at most once per animation frame,
  // since maplibre fires "move" per gesture frame and a raw zoom would
  // rebuild the glyph polygons on each one. React itself skips the re-render
  // when the quantized value is unchanged.
  useEffect(() => {
    if (!mapReady || !mapRef.current) return
    const map = mapRef.current
    const quantizedZoom = () => Math.round(map.getZoom() * 10) / 10
    let frame: number | null = null
    const syncZoom = () => {
      if (frame !== null) return
      frame = requestAnimationFrame(() => {
        frame = null
        setZoom(quantizedZoom())
      })
    }
    const syncBounds = () => setViewBounds(map.getBounds().toArray() as [[number, number], [number, number]])
    map.on("move", syncZoom)
    map.on("moveend", syncBounds)
    setZoom(quantizedZoom())
    syncBounds()
    return () => {
      if (frame !== null) cancelAnimationFrame(frame)
      map.off("move", syncZoom)
      map.off("moveend", syncBounds)
    }
  }, [mapReady])

  const fit = useCallback(() => {
    if (!geo || !mapRef.current) return
    const b = bounds(geo)
    if (!b) return
    mapRef.current.fitBounds(b, { padding: 48, duration: 0 })
  }, [geo])

  // Fits once, and only when the container has a size: a map created while its
  // pane is 0x0 (Activity-hidden, or not yet laid out) would compute a
  // world-zoom camera that `resize()` never corrects.
  const firstFitIfSized = useCallback(() => {
    const el = containerRef.current
    if (!geo || !mapReady || fittedGeneration.current === mapGeneration || !el) return
    if (el.clientWidth === 0 || el.clientHeight === 0) return
    // The container may already be final while maplibre's transform still holds
    // the size it was created with; sync it so fitBounds sees the real viewport.
    mapRef.current?.resize()
    fit()
    fittedGeneration.current = mapGeneration
  }, [geo, mapReady, mapGeneration, fit])
  // The resize observer outlives renders, so it calls through a ref.
  const firstFitRef = useRef(firstFitIfSized)
  firstFitRef.current = firstFitIfSized

  useEffect(() => {
    firstFitIfSized()
  }, [firstFitIfSized])

  return { containerRef, mapRef, overlayRef, mapReady, failure, mapGeneration, zoom, viewBounds, fit }
}

/** Pushes layers and pick handlers onto the overlay once the map is ready. Separate from useMaplibre so the layers, which need zoom and viewBounds, can be computed after the map exists. */
export function useOverlayProps(map: Maplibre, layers: Layer[], onHover: HoverHandler, onClick: ClickHandler): void {
  useEffect(() => {
    if (!map.mapReady || !map.overlayRef.current) return
    map.overlayRef.current.setProps({ layers, onHover, onClick })
  }, [map.mapReady, map.overlayRef, layers, onHover, onClick])
}
