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
import { buildBaseLayers, buildGlyphLayers, type BuiltLayers, type LayerTarget } from "./layers"
import type {
  Bounds,
  LngLat,
  PickMode,
  Scene,
  SceneGroup,
  SceneHover,
  ScenePick,
  Viewport,
} from "./scene"

type ClickHandler = NonNullable<MapboxOverlayProps["onClick"]>
type HoverHandler = NonNullable<MapboxOverlayProps["onHover"]>

export interface MapCanvasHandle {
  /** Frame `fitBounds`. */
  fit(): void
  flyTo(center: LngLat, zoom?: number): void
}

interface SharedProps {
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
  handleRef?: Ref<MapCanvasHandle>
  className?: string
  children?: ReactNode
}

/**
 * `groups` is the bottom-to-top layer list, `scene` the single-group form with id `""` and bare deck ids.
 */
export type MapCanvasProps = SharedProps &
  ({ groups: SceneGroup[]; scene?: never } | { scene: Scene; groups?: never })

/** The scene id a deck pick carries, typed by the layer it came from. */
function pickOf(info: PickingInfo, index: ReadonlyMap<string, LayerTarget>): ScenePick | null {
  // deck already reports the outermost layer here.
  const target = info.layer ? index.get(info.layer.id) : undefined
  if (!target) return null
  const layer = target.group === "" ? {} : { layer: target.group }
  switch (target.kind) {
    case "raster": {
      const pixel = (info as { bitmap?: { pixel?: number[] } | null }).bitmap?.pixel
      if (!pixel || target.rasterId === undefined) return null
      return {
        kind: "cell",
        id: target.rasterId,
        column: pixel[0],
        row: pixel[1],
        ...layer,
      }
    }
    case "shapes": {
      const shapeId = (info.object as { properties?: { id?: unknown } } | null | undefined)
        ?.properties?.id
      return typeof shapeId === "string" ? { kind: "shape", id: shapeId, ...layer } : null
    }
    case "edges":
    case "flows":
    case "dots":
    case "pies": {
      const id = (info.object as { id?: unknown } | null | undefined)?.id
      if (typeof id !== "string") return null
      return {
        kind: target.kind === "edges" || target.kind === "flows" ? "line" : "point",
        id,
        ...layer,
      }
    }
    default:
      return null
  }
}

/** The topmost pick, then each later pick from a `"stack"` group. */
function stackPicks(picks: ScenePick[], modes: ReadonlyMap<string, PickMode>): ScenePick[] {
  const [top, ...rest] = picks
  if (!top) return []
  return [top, ...rest.filter((p) => modes.get(p.layer ?? "") === "stack")]
}

function checkGroups(groups: readonly SceneGroup[], allowEmpty: boolean): void {
  const seen = new Set<string>()
  for (const g of groups) {
    if (g.id === "" && !allowEmpty) throw new Error("Map group id must not be empty")
    if (g.id.includes("/")) throw new Error(`Map group id "${g.id}" must not contain "/"`)
    if (seen.has(g.id)) throw new Error(`Duplicate map group id "${g.id}"`)
    seen.add(g.id)
  }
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
    groups: groupsProp,
    viewport,
    fitBounds,
    styleUrls,
    mode,
    onPick,
    onHover,
    onLasso,
    onViewport,
    interleaved,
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
  })
  const latest = useLatest({ onLasso, onViewport })

  useImperativeHandle(handleRef, () => ({ fit: host.fit, flyTo: host.flyTo }), [
    host.fit,
    host.flyTo,
  ])

  const groups = useMemo<SceneGroup[]>(() => {
    const list = groupsProp ?? [{ id: "", scene: scene!, pick: "top" as const }]
    checkGroups(list, groupsProp === undefined)
    return list
  }, [groupsProp, scene])
  const modes = useMemo(() => new Map(groups.map((g) => [g.id, g.pick])), [groups])
  const stacking = groups.some((g) => g.pick === "stack")

  // Cached per group by scene identity and host.generation, so a new map instance rebuilds.
  const generation = host.generation
  const baseCache = useRef<{
    generation: number
    byGroup: Map<string, { scene: Scene; pickable: boolean; built: BuiltLayers }>
  }>({ generation, byGroup: new Map() })
  const bases = useMemo(() => {
    if (baseCache.current.generation !== generation)
      baseCache.current = { generation, byGroup: new Map() }
    const byGroup = new Map<string, { scene: Scene; pickable: boolean; built: BuiltLayers }>()
    const built = groups.map((g) => {
      const pickable = g.pick !== "none"
      let entry = baseCache.current.byGroup.get(g.id)
      if (!entry || entry.scene !== g.scene || entry.pickable !== pickable)
        entry = {
          scene: g.scene,
          pickable,
          built: buildBaseLayers(g.scene, g.id, pickable),
        }
      byGroup.set(g.id, entry)
      return entry.built
    })
    baseCache.current.byGroup = byGroup
    return built
  }, [groups, generation])
  // Glyph sizes are pixels converted to degrees, so they depend on zoom and theme.
  const glyphs = useMemo(() => {
    void generation
    return groups.map((g) =>
      buildGlyphLayers(g.scene, host.zoom, isDark ? "dark" : "light", g.id, g.pick !== "none"),
    )
  }, [groups, host.zoom, isDark, generation])
  const index = useMemo(() => {
    const merged = new Map<string, LayerTarget>()
    for (const { index: i } of [...bases, ...glyphs]) for (const [k, v] of i) merged.set(k, v)
    return merged
  }, [bases, glyphs])
  const beforeId = host.beforeId
  const layers = useMemo(() => {
    const all = groups.flatMap((_, i) => [...bases[i]!.layers, ...glyphs[i]!.layers])
    if (!interleaved) return all
    // Interleaved layers share maplibre's depth buffer, which would cut flat 2D layers through with the basemap's
    // roads and labels; draw them in list order instead. `beforeId` is read by deck's maplibre integration but missing from deck's layer prop types.
    const flat = {
      parameters: { depthCompare: "always", depthWriteEnabled: false },
    }
    return all.map((l) =>
      l.clone({ ...flat, ...(beforeId ? { beforeId } : {}) } as Parameters<typeof l.clone>[0]),
    )
  }, [groups, bases, glyphs, interleaved, beforeId])

  const onClick = useCallback<ClickHandler>(
    (info, event) => {
      const shift = (event.srcEvent as MouseEvent | undefined)?.shiftKey ?? false
      onPick(pickOf(info, index), { shift })
    },
    [onPick, index],
  )
  const { pickAll, awaitIdle } = host
  const onDeckHover = useCallback<HoverHandler>(
    (info) => {
      const picks = stacking
        ? stackPicks(
            pickAll(info.x, info.y)
              .map((i) => pickOf(i, index))
              .filter((p): p is ScenePick => p !== null),
            modes,
          )
        : [pickOf(info, index)].filter((p): p is ScenePick => p !== null)
      onHover(picks.length ? { pick: picks[0]!, picks, x: info.x, y: info.y } : null)
    },
    [onHover, stacking, pickAll, index, modes],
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
