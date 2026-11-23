/** Scene to deck.gl layers, split so a zoom or theme change rebuilds only the glyph half. */

import type { Layer } from "@deck.gl/core"
import { COORDINATE_SYSTEM } from "@deck.gl/core"
import {
  BitmapLayer,
  GeoJsonLayer,
  PathLayer,
  ScatterplotLayer,
  SolidPolygonLayer,
} from "@deck.gl/layers"
import type { LngLat, Rgb, Scene, SceneLine, SceneRaster, SceneShape, SceneWedge } from "./scene"

type Rgba = [number, number, number, number]

/** The theme's ink: the selection ring's colour here, and the one neutral a caller may paint its own glyphs in. */
export function themeForeground(theme: "light" | "dark"): Rgb {
  return theme === "dark" ? [245, 245, 245] : [10, 10, 10]
}

const withAlpha = ([r, g, b]: Rgb, alpha: number): Rgba => [r, g, b, Math.round(alpha * 255)]

/** Degrees of longitude and latitude per screen pixel, web mercator, 512px tiles. */
function degPerPx(zoom: number, latitude: number): { x: number; y: number } {
  const x = 360 / (512 * 2 ** zoom)
  const y = x * Math.cos((latitude * Math.PI) / 180)
  return { x, y }
}

interface WedgeAngle {
  color: Rgb
  start: number
  end: number
}

/** Each wedge's start and end angle, radians from 12 o'clock, counterclockwise, in input order. */
function wedgeAngles(wedges: SceneWedge[]): WedgeAngle[] {
  const total = wedges.reduce((sum, w) => sum + w.value, 0)
  let angle = 0
  return wedges.map((w) => {
    const span = total > 0 ? (w.value / total) * 2 * Math.PI : 0
    const start = angle
    const end = start + span
    angle = end
    return { color: w.color, start, end }
  })
}

/** A split circle's wedge angles, the lower half mirroring the upper so `wedgePolygon` gets `start > end` for it. */
function halfWedgeAngles(wedges: SceneWedge[], half: "upper" | "lower"): WedgeAngle[] {
  const total = wedges.reduce((sum, w) => sum + w.value, 0)
  let angle = -Math.PI / 2
  return wedges.map((w) => {
    const span = total > 0 ? (w.value / total) * Math.PI : 0
    const start = angle
    const end = half === "upper" ? start + span : start - span
    angle = end
    return { color: w.color, start, end }
  })
}

/** A closed lng/lat polygon for one wedge, its arc sampled at 5 points per radian like PyPSA. */
function wedgePolygon(
  center: LngLat,
  radiusPx: number,
  start: number,
  end: number,
  dpp: { x: number; y: number },
): LngLat[] {
  const [cx, cy] = center
  const span = end - start
  const pointCount = Math.ceil(5 * Math.abs(span)) + 1
  const arc: LngLat[] = []
  for (let i = 0; i < pointCount; i++) {
    const t = pointCount === 1 ? start : start + (span * i) / (pointCount - 1)
    arc.push([cx - radiusPx * Math.sin(t) * dpp.x, cy + radiusPx * Math.cos(t) * dpp.y])
  }
  return [center, ...arc, center]
}

/** An isosceles arrow head centred on the `from`-`to` midpoint, tip toward `to`, empty for a zero head or coincident points. */
function arrowPolygon(
  from: LngLat,
  to: LngLat,
  headPx: number,
  dpp: { x: number; y: number },
): LngLat[] {
  if (headPx === 0) return []
  const [x0, y0] = from
  const [x1, y1] = to
  const dxPx = (x1 - x0) / dpp.x
  const dyPx = (y1 - y0) / dpp.y
  const len = Math.hypot(dxPx, dyPx)
  if (len === 0) return []
  const dirX = dxPx / len
  const dirY = dyPx / len
  const perpX = -dirY
  const perpY = dirX
  const mPxX = dxPx / 2
  const mPxY = dyPx / 2
  const half = headPx / 2
  const toLngLat = (px: number, py: number): LngLat => [x0 + px * dpp.x, y0 + py * dpp.y]
  const tip = toLngLat(mPxX + dirX * half, mPxY + dirY * half)
  const base1 = toLngLat(mPxX - dirX * half + perpX * half, mPxY - dirY * half + perpY * half)
  const base2 = toLngLat(mPxX - dirX * half - perpX * half, mPxY - dirY * half - perpY * half)
  return [tip, base1, base2]
}

interface EdgeRow {
  id: string
  path: LngLat[]
  color: Rgba
  width: number
}

interface DotRow {
  id: string
  position: LngLat
  radius: number
  color: Rgba
}

interface PolygonRow {
  id: string
  polygon: LngLat[]
  color: Rgba
}

interface RingRow {
  id: string
  position: LngLat
  radius: number
}

const visibleLines = (scene: Scene): SceneLine[] =>
  scene.lines.filter((l) => !scene.hidden.has(l.layer))

export const RASTER_LAYER_PREFIX = "raster:"
export const SHAPES_LAYER_ID = "shapes"

const CLEAR: Rgba = [0, 0, 0, 0]

// An opacity change copies a raster or shape but shares its buffers and geometry, so the
// image and the feature collection are cached on those to keep deck from re-uploading or re-tessellating.
const images = new WeakMap<object, ImageBitmap>()
interface ShapeFeature {
  type: "Feature"
  geometry: SceneShape["geometry"]
  properties: { id: string }
}
const features = new WeakMap<object, ShapeFeature>()
let lastCollection: { features: unknown[]; collection: unknown } | null = null

function imageOf(r: SceneRaster): ImageBitmap {
  let image = images.get(r.pixels)
  if (!image) {
    image = new ImageData(
      r.pixels as Uint8ClampedArray<ArrayBuffer>,
      r.width,
      r.height,
    ) as unknown as ImageBitmap
    images.set(r.pixels, image)
  }
  return image
}

function rasterLayer(r: SceneRaster): BitmapLayer {
  return new BitmapLayer({
    id: `${RASTER_LAYER_PREFIX}${r.id}`,
    bounds: [r.bounds.west, r.bounds.south, r.bounds.east, r.bounds.north],
    image: imageOf(r),
    _imageCoordinateSystem: COORDINATE_SYSTEM.LNGLAT,
    textureParameters: { minFilter: "nearest", magFilter: "nearest" },
    opacity: r.alpha,
    pickable: true,
  })
}

function shapesLayer(shapes: SceneShape[]): GeoJsonLayer {
  const byId = new Map(shapes.map((s) => [s.id, s]))
  const colorOf = (id: string | undefined, key: "fill" | "stroke"): Rgba => {
    const c = id === undefined ? undefined : byId.get(id)?.[key]
    return c ? withAlpha(c, 1) : CLEAR
  }
  const list = shapes.map((s) => {
    let feature = features.get(s.geometry)
    if (feature?.properties.id !== s.id) {
      feature = { type: "Feature", geometry: s.geometry, properties: { id: s.id } }
      features.set(s.geometry, feature)
    }
    return feature
  })
  if (
    !lastCollection ||
    lastCollection.features.length !== list.length ||
    lastCollection.features.some((f, i) => f !== list[i])
  )
    lastCollection = { features: list, collection: { type: "FeatureCollection", features: list } }
  const sized = (id: string | undefined, key: "widthPx" | "radiusPx") =>
    (id === undefined ? undefined : byId.get(id))?.[key] ?? 0
  // Colours are baked opaque and the shared alpha rides on the layer, so a slider step changes no data.
  const colours = shapes.map((s) => `${s.fill}|${s.stroke}|${s.widthPx}|${s.radiusPx}`).join(";")
  return new GeoJsonLayer({
    id: SHAPES_LAYER_ID,
    data: lastCollection.collection as never,
    filled: true,
    stroked: true,
    pointType: "circle",
    pointRadiusUnits: "pixels",
    lineWidthUnits: "pixels",
    opacity: shapes[0]?.alpha ?? 1,
    getFillColor: (f) => colorOf((f.properties as { id?: string })?.id, "fill"),
    getLineColor: (f) => colorOf((f.properties as { id?: string })?.id, "stroke"),
    getPointRadius: (f) => sized((f.properties as { id?: string })?.id, "radiusPx"),
    getLineWidth: (f) => sized((f.properties as { id?: string })?.id, "widthPx"),
    updateTriggers: {
      getFillColor: colours,
      getLineColor: colours,
      getPointRadius: colours,
      getLineWidth: colours,
    },
    pickable: true,
  })
}

/** The zoom-independent layers: rasters, shapes, visible lines, and a dot for every point without wedges. */
export function buildBaseLayers(scene: Scene): Layer[] {
  const edgeRows: EdgeRow[] = visibleLines(scene).map((l) => ({
    id: l.id,
    path: l.path,
    color: withAlpha(l.color, l.ring ? 1 : l.alpha),
    width: l.ring ? l.widthPx + 2 : l.widthPx,
  }))
  const edges = new PathLayer<EdgeRow>({
    id: "edges",
    data: edgeRows,
    getPath: (d) => d.path as [number, number][],
    getColor: (d) => d.color,
    getWidth: (d) => d.width,
    widthUnits: "pixels",
    pickable: true,
  })

  const dotRows: DotRow[] = scene.points
    .filter((p) => p.wedges.length === 0 && !p.lower)
    .map((p) => ({
      id: p.id,
      position: p.position,
      radius: p.radiusPx,
      color: withAlpha(p.fill, p.alpha),
    }))
  const dots = new ScatterplotLayer<DotRow>({
    id: "dots",
    data: dotRows,
    getPosition: (d) => d.position as [number, number],
    getRadius: (d) => d.radius,
    radiusUnits: "pixels",
    filled: true,
    getFillColor: (d) => d.color,
    pickable: true,
  })

  return [...scene.rasters.map(rasterLayer), shapesLayer(scene.shapes), edges, dots]
}

/** The zoom-dependent layers: flow arrows, pie wedges, and the selection rings in the theme foreground. */
export function buildGlyphLayers(scene: Scene, zoom: number, theme: "light" | "dark"): Layer[] {
  const foreground = withAlpha(themeForeground(theme), 1)
  const lines = visibleLines(scene)

  const flowRows: PolygonRow[] = []
  for (const l of lines) {
    if (!l.arrow) continue
    const first = l.path[0]
    const last = l.path.at(-1)
    if (!first || !last) continue
    const dpp = degPerPx(zoom, (first[1] + last[1]) / 2)
    const [from, to] = l.arrow.direction === 1 ? [first, last] : [last, first]
    const polygon = arrowPolygon(from, to, l.arrow.headPx, dpp)
    if (polygon.length === 0) continue
    flowRows.push({ id: l.id, polygon, color: withAlpha(l.color, l.alpha) })
  }
  const flows = new SolidPolygonLayer<PolygonRow>({
    id: "flows",
    data: flowRows,
    getPolygon: (d) => d.polygon as [number, number][],
    getFillColor: (d) => d.color,
    pickable: true,
  })

  const pieRows: PolygonRow[] = []
  for (const p of scene.points) {
    const dpp = degPerPx(zoom, p.position[1])
    const push = (radiusPx: number, angles: WedgeAngle[]) => {
      for (const w of angles) {
        pieRows.push({
          id: p.id,
          polygon: wedgePolygon(p.position, radiusPx, w.start, w.end, dpp),
          color: withAlpha(w.color, p.alpha),
        })
      }
    }
    if (p.lower) {
      push(p.radiusPx, halfWedgeAngles(p.wedges, "upper"))
      push(p.lower.radiusPx, halfWedgeAngles(p.lower.wedges, "lower"))
    } else {
      push(p.radiusPx, wedgeAngles(p.wedges))
    }
  }
  const pies = new SolidPolygonLayer<PolygonRow>({
    id: "pies",
    data: pieRows,
    getPolygon: (d) => d.polygon as [number, number][],
    getFillColor: (d) => d.color,
    pickable: true,
  })

  const ringRows: RingRow[] = scene.points
    .filter((p) => p.ring)
    .map((p) => ({ id: p.id, position: p.position, radius: p.radiusPx + 2 }))
  const selected = new ScatterplotLayer<RingRow>({
    id: "selected",
    data: ringRows,
    getPosition: (d) => d.position as [number, number],
    getRadius: (d) => d.radius,
    radiusUnits: "pixels",
    stroked: true,
    filled: false,
    getLineColor: foreground,
    getLineWidth: 2,
    lineWidthUnits: "pixels",
    pickable: false,
  })

  return [flows, pies, selected]
}
