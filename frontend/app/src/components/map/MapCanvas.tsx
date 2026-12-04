/** The engine's surface: a maplibre basemap with the deck.gl overlay drawing a `Scene`, the lasso gesture, and the quantized camera. */
import {
  useCallback,
  useEffect,
  useImperativeHandle,
  useMemo,
  useRef,
  useState,
  type ReactNode,
  type Ref,
} from "react"
import type { PickingInfo } from "@deck.gl/core"
import type { MapboxOverlayProps } from "@deck.gl/mapbox"
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { cn } from "@/lib/utils"
import { useIsDark } from "@/lib/theme"
import { useBasemapStyle, type StyleUrls } from "./basemap"
import { useMapHost } from "./host"
import { RASTER_LAYER_PREFIX, SHAPES_LAYER_ID, buildBaseLayers, buildGlyphLayers } from "./layers"
import type { Bounds, LngLat, Scene, SceneHover, ScenePick, Viewport } from "./scene"

type ClickHandler = NonNullable<MapboxOverlayProps["onClick"]>
type HoverHandler = NonNullable<MapboxOverlayProps["onHover"]>

export interface MapCanvasHandle {
  /** Frame `fitBounds`. */
  fit(): void
  flyTo(center: LngLat, zoom?: number): void
}

export interface MapCanvasProps {
  scene: Scene
  /** The caller's camera; null means none yet, so the first fit frames `fitBounds`. */
  viewport: Viewport | null
  fitBounds: Bounds | null
  styleUrls: StyleUrls
  mode: "pan" | "lasso"
  onPick(pick: ScenePick | null, mods: { shift: boolean }): void
  onHover(hover: SceneHover | null): void
  /** The lasso polygon in lng/lat, at least three points. */
  onLasso(polygon: LngLat[], mods: { shift: boolean }): void
  /** After every move, the quantized camera (centre to 3 decimals, zoom to 1) and the visible bounds. */
  onViewport(viewport: Viewport, bounds: Bounds): void
  /** Draw the layers inside the basemap, under its labels. Read once when the map is created. */
  interleaved?: boolean
  /** Reports every pick under the cursor on hover, read once at creation. */
  multiPick?: boolean
  handleRef?: Ref<MapCanvasHandle>
  className?: string
  children?: ReactNode
}

const LINE_LAYERS = new Set(["edges", "flows"])
const POINT_LAYERS = new Set(["dots", "pies"])

/** The scene id a deck pick carries, typed by the layer it came from. */
function pickOf(info: PickingInfo): ScenePick | null {
  // deck already reports the outermost layer here.
  const layer = info.layer?.id
  if (!layer) return null
  if (layer.startsWith(RASTER_LAYER_PREFIX)) {
    const pixel = (info as { bitmap?: { pixel?: number[] } | null }).bitmap?.pixel
    if (!pixel) return null
    return {
      kind: "cell",
      id: layer.slice(RASTER_LAYER_PREFIX.length),
      column: pixel[0],
      row: pixel[1],
    }
  }
  if (layer === SHAPES_LAYER_ID) {
    const shapeId = (info.object as { properties?: { id?: unknown } } | null | undefined)
      ?.properties?.id
    return typeof shapeId === "string" ? { kind: "shape", id: shapeId } : null
  }
  const id = (info.object as { id?: unknown } | null | undefined)?.id
  if (typeof id !== "string") return null
  if (LINE_LAYERS.has(layer)) return { kind: "line", id }
  if (POINT_LAYERS.has(layer)) return { kind: "point", id }
  return null
}

const sameViewport = (a: Viewport, b: Viewport | null): boolean =>
  b !== null && a.zoom === b.zoom && a.center[0] === b.center[0] && a.center[1] === b.center[1]

/** The latest value of a prop, for effects that must not re-run when the caller passes a fresh callback. */
function useLatest<T>(value: T): { readonly current: T } {
  const ref = useRef(value)
  ref.current = value
  return ref
}

export function MapCanvas(props: MapCanvasProps) {
  const {
    scene,
    viewport,
    fitBounds,
    styleUrls,
    mode,
    onPick,
    onHover,
    onLasso,
    onViewport,
    interleaved,
    multiPick,
    handleRef,
    className,
    children,
  } = props
  const style = useBasemapStyle(styleUrls)
  const isDark = useIsDark()
  const host = useMapHost({
    style,
    mode,
    fitBounds,
    firstFit: viewport === null,
    interleaved,
    multiPick,
  })
  const latest = useLatest({ onLasso, onViewport })

  useImperativeHandle(handleRef, () => ({ fit: host.fit, flyTo: host.flyTo }), [
    host.fit,
    host.flyTo,
  ])

  // Glyphs are drawn in degrees from pixel sizes, so they also follow zoom and the theme foreground.
  // host.generation is read only as a rebuild key, so a new map instance gets fresh layers.
  const generation = host.generation
  const baseLayers = useMemo(() => {
    void generation
    return buildBaseLayers(scene)
  }, [scene, generation])
  const glyphLayers = useMemo(() => {
    void generation
    return buildGlyphLayers(scene, host.zoom, isDark ? "dark" : "light")
  }, [scene, host.zoom, isDark, generation])
  const beforeId = host.beforeId
  const layers = useMemo(() => {
    const all = [...baseLayers, ...glyphLayers]
    if (!interleaved) return all
    // Interleaved layers share maplibre's depth buffer, which would cut flat 2D layers through with the basemap's
    // roads and labels; draw them in list order instead. `beforeId` is read by deck's maplibre integration but missing from deck's layer prop types.
    const flat = { parameters: { depthCompare: "always", depthWriteEnabled: false } }
    return all.map((l) =>
      l.clone({ ...flat, ...(beforeId ? { beforeId } : {}) } as Parameters<typeof l.clone>[0]),
    )
  }, [baseLayers, glyphLayers, interleaved, beforeId])

  const onClick = useCallback<ClickHandler>(
    (info, event) => {
      const shift = (event.srcEvent as MouseEvent | undefined)?.shiftKey ?? false
      onPick(pickOf(info), { shift })
    },
    [onPick],
  )
  const { multiPick: multiPickOn, pickAll, awaitIdle } = host
  const onDeckHover = useCallback<HoverHandler>(
    (info) => {
      if (multiPickOn) {
        const picks = pickAll(info.x, info.y)
          .map(pickOf)
          .filter((p): p is ScenePick => p !== null)
        onHover(picks.length ? { pick: picks[0], picks, x: info.x, y: info.y } : null)
        return
      }
      const pick = pickOf(info)
      onHover(pick ? { pick, picks: [pick], x: info.x, y: info.y } : null)
    },
    [onHover, multiPickOn, pickAll],
  )

  useEffect(() => {
    if (!host.ready || !host.overlayRef.current) return
    host.overlayRef.current.setProps({ layers, onHover: onDeckHover, onClick })
    awaitIdle()
  }, [host.ready, host.overlayRef, layers, onDeckHover, onClick, awaitIdle])

  // A `viewport` prop equal to the last report is the caller echoing it, any other is a jump.
  const reported = useRef<Viewport | null>(null)
  useEffect(() => {
    if (!host.view) return
    reported.current = host.view.viewport
    latest.current.onViewport(host.view.viewport, host.view.bounds)
  }, [host.view, latest])

  // A recreated map starts at maplibre's default camera, so the last report is stale.
  useEffect(() => {
    reported.current = null
  }, [host.generation])

  useEffect(() => {
    const map = host.mapRef.current
    if (!host.ready || !map || !viewport || sameViewport(viewport, reported.current)) return
    map.jumpTo({
      center: [viewport.center[0], viewport.center[1]],
      zoom: viewport.zoom,
    })
  }, [host.ready, host.generation, host.mapRef, viewport])

  const [lassoPoints, setLassoPoints] = useState<[number, number][]>([])
  const dragging = useRef(false)

  const surfacePoint = (e: { clientX: number; clientY: number }): [number, number] => {
    const rect = host.containerRef.current!.getBoundingClientRect()
    return [e.clientX - rect.left, e.clientY - rect.top]
  }

  const onLassoDown = (e: React.PointerEvent<SVGSVGElement>) => {
    e.currentTarget.setPointerCapture(e.pointerId)
    dragging.current = true
    setLassoPoints([surfacePoint(e)])
  }

  const onLassoMove = (e: React.PointerEvent<SVGSVGElement>) => {
    if (!dragging.current) return
    setLassoPoints((pts) => [...pts, surfacePoint(e)])
  }

  /** A pointer lost mid-drag resets like pointer-up without reporting. */
  const onLassoCancel = () => {
    dragging.current = false
    setLassoPoints([])
  }

  const onLassoUp = (e: React.PointerEvent<SVGSVGElement>) => {
    const map = host.mapRef.current
    const wasDragging = dragging.current
    dragging.current = false
    setLassoPoints([])
    if (!wasDragging || !map) return
    const polygon: LngLat[] = lassoPoints.map(([x, y]) => {
      const ll = map.unproject([x, y])
      return [ll.lng, ll.lat]
    })
    if (polygon.length < 3) return
    latest.current.onLasso(polygon, { shift: e.shiftKey })
  }

  return (
    <div
      className={cn("relative h-full w-full overflow-hidden", className)}
      data-map-idle={host.idle && !host.failure ? "true" : "false"}
    >
      <div className="absolute inset-0">
        {/* maplibre's stylesheet forces position relative on its container, so size it explicitly. */}
        <div ref={host.containerRef} className="h-full w-full" />
        {/* The legend fills the top of a phone-sized map, so the notice sits in the band above the dock. */}
        {host.failure && (
          <Empty className="absolute inset-0 border-0 max-md:justify-end max-md:pb-40">
            <EmptyHeader>
              <EmptyTitle>The map needs WebGL2</EmptyTitle>
              <EmptyDescription>{host.failure}</EmptyDescription>
            </EmptyHeader>
          </Empty>
        )}
        {mode === "lasso" && !host.failure && (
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
      {children}
    </div>
  )
}
