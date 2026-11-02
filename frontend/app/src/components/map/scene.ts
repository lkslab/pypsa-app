/** The engine's domain-free input contract: a `Scene` of points and lines sized in pixels, plus the viewport and pick shapes reported back. */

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

/** Lines whose `layer` is in `hidden` are neither drawn nor pickable. */
export interface Scene {
  points: ScenePoint[]
  lines: SceneLine[]
  hidden: ReadonlySet<string>
}

export type ScenePick = { kind: "point"; id: string } | { kind: "line"; id: string }

/** A hover over `pick`, with the pointer's surface pixel offset. */
export interface SceneHover {
  pick: ScenePick
  x: number
  y: number
}
