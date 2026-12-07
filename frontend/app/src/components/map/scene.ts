/** The engine's domain-free input contract: a `Scene` of points, lines, rasters and shapes. */

export type Rgb = readonly [number, number, number]

export type LngLat = readonly [number, number]

export interface Viewport {
  center: LngLat
  zoom: number
}

export interface Bounds {
  west: number
  south: number
  east: number
  north: number
}

export interface SceneWedge {
  value: number
  color: Rgb
}

/** One glyph, a dot when `wedges` is empty without `lower`, a pie with `wedges`, a split glyph when `lower` is set. */
export interface ScenePoint {
  id: string
  position: LngLat
  radiusPx: number
  fill: Rgb
  wedges: SceneWedge[]
  lower?: { radiusPx: number; wedges: SceneWedge[] }
  alpha: number
  ring: boolean
}

/** One edge along `path`, filtered by `layer` against `Scene.hidden`, with an optional flow head at the midpoint. */
export interface SceneLine {
  id: string
  layer: string
  path: LngLat[]
  widthPx: number
  color: Rgb
  alpha: number
  ring: boolean
  arrow?: { headPx: number; direction: 1 | -1 }
}

/** A client-painted bitmap over `bounds`. `pixels` is RGBA, row 0 the north row, `width*height*4` long, masked cells `[0,0,0,0]`. */
export interface SceneRaster {
  id: string
  bounds: Bounds
  width: number
  height: number
  pixels: Uint8ClampedArray
  alpha: number
}

/** A GeoJSON geometry, structurally. */
export type GeoJsonGeometry = { type: string; coordinates: unknown }

/** One GeoJSON shape; a null `fill` or `stroke` is not drawn. Points use `radiusPx`, lines and outlines `widthPx`. */
export interface SceneShape {
  id: string
  geometry: GeoJsonGeometry
  fill: Rgb | null
  stroke: Rgb | null
  widthPx: number
  radiusPx: number
  alpha: number
}

/** Lines whose `layer` is in `hidden` are neither drawn nor pickable. */
export interface Scene {
  points: ScenePoint[]
  lines: SceneLine[]
  rasters: SceneRaster[]
  shapes: SceneShape[]
  hidden: ReadonlySet<string>
}

/**
 * Raster picks give bitmap `column` and `row`, row 0 north. `layer` is the source group id.
 */
export type ScenePick =
  | { kind: "point"; id: string; layer?: string }
  | { kind: "line"; id: string; layer?: string }
  | { kind: "cell"; id: string; column: number; row: number; layer?: string }
  | { kind: "shape"; id: string; layer?: string }

/** How a group answers the pointer: joins hover stacks, only when topmost, or not at all. */
export type PickMode = "stack" | "top" | "none"

/** One layer's scene. `id` must be unique and free of `/`, it prefixes deck ids. */
export interface SceneGroup {
  id: string
  scene: Scene
  pick: PickMode
}

/** A hover over `pick`, with the pointer's surface pixel offset. `picks` is every pick under it, topmost first (just `[pick]` in single-pick mode). */
export interface SceneHover {
  pick: ScenePick
  picks: ScenePick[]
  x: number
  y: number
}
