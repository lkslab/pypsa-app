/** An input file's or a capacity map's payload as a map-engine scene: a raster, shapes or pies, with its legend and hover text. */
import {
  radiusFor,
  type Bounds,
  type GeoJsonGeometry,
  type Rgb,
  type Scene,
  type ScenePick,
  type ScenePoint,
  type SceneShape,
} from "@/components/map"
import {
  MARK_STROKE_PX,
  POINT_MIN_RADIUS_PX,
  categoryColors,
  cellStep,
  formatLonLat,
  geoScale,
  lineWidths,
  nameOf,
  numberProp,
  pieBbox,
  pieRadius,
  visibleUnit,
  type Feature,
  type GeoPayload,
  type GeoScale,
  type GeometryPayload,
  type GridPayload,
} from "@/features/charts/geo-style"
import { formatQuantity, quantityParts } from "@/features/charts/format"
import { chartPalette, type ChartPalette } from "@/features/charts/palette"
import { parseColor } from "@/lib/registry/colour"

type MapPayload = GridPayload | GeometryPayload | GeoPayload

export interface LegendItem {
  color: string
  label: string
}

export interface LayerLegend {
  name: string
  unit: string | undefined
  scale:
    | { kind: "ramp"; gradient: string; low: string; high: string }
    | { kind: "bands"; pieces: LegendItem[] }
    | { kind: "categories"; items: LegendItem[] }
    | null
  hint: string | null
}

/** A hovered value split for display: the number to set in bold and the unit beside it. */
export interface HoverValue {
  number: string
  unit: string
}

const hoverValue = (value: number | null, unit: string | null | undefined): HoverValue =>
  value === null ? { number: "–", unit: "" } : quantityParts(value, unit)

export type LayerHover =
  | {
      kind: "cell"
      name: string
      where: string
      value: HoverValue | null
      category: LegendItem | null
    }
  | {
      kind: "feature"
      name: string
      category: LegendItem | null
      value: HoverValue | null
    }
  | {
      kind: "pie"
      name: string
      where: string
      total: HoverValue
      slices: { item: LegendItem; value: HoverValue }[]
    }

export interface MapLayer {
  /** One raster (grid), the shapes (geometry) or the pies as points (capacity map) */
  scene: Scene
  /** The fit target. */
  bounds: Bounds
  legend: LayerLegend
  defaultOpacity: number
  hover(pick: ScenePick): LayerHover | null
}

const GRID_OPACITY = 0.8
const POLYGON_OPACITY = 0.75
const POINT_RADIUS_PX = 4
const POINT_MAX_RADIUS_PX = 16
const CHOROPLETH_BORDER_PX = 0.5
const WHITE: Rgb = [255, 255, 255]
const TOTAL = "total"

const emptyScene = (): Scene => ({
  points: [],
  lines: [],
  rasters: [],
  shapes: [],
  hidden: new Set(),
})

const legendScale = (scale: GeoScale, unit: string | undefined): LayerLegend["scale"] =>
  scale.legend.kind === "bands"
    ? { kind: "bands", pieces: scale.legend.pieces }
    : {
        kind: "ramp",
        gradient: scale.legend.gradient,
        low: formatQuantity(scale.legend.low, unit),
        high: formatQuantity(scale.legend.high, unit),
      }

/** A step in degrees, up to three decimals. */
const degrees = (step: number): string => String(Number(Math.abs(step).toFixed(3)))

function gridLayer(payload: GridPayload, palette: ChartPalette): MapLayer {
  const { data, definition } = payload
  const unit = visibleUnit(payload.unit)
  const query = definition.source === "grid" ? definition.query : null
  const [west, south, east, north] = data.bbox
  const dx = cellStep(data.x, east - west)
  const dy = cellStep(data.y, north - south)
  const bounds: Bounds = {
    west: Math.min(...data.x) - Math.abs(dx) / 2,
    east: Math.max(...data.x) + Math.abs(dx) / 2,
    south: Math.min(...data.y) - Math.abs(dy) / 2,
    north: Math.max(...data.y) + Math.abs(dy) / 2,
  }
  // Pixel column i is the i-th westmost x, pixel row j the j-th northmost y.
  const columns = data.x.map((_, i) => i).sort((a, b) => data.x[a]! - data.x[b]!)
  const rows = data.y.map((_, j) => j).sort((a, b) => data.y[b]! - data.y[a]!)
  const valueAt = (column: number, row: number): number | null => {
    const value = data.values[rows[row]!]?.[columns[column]!]
    return typeof value === "number" && Number.isFinite(value) ? value : null
  }
  const width = columns.length
  const height = rows.length
  const values: number[] = []
  for (let row = 0; row < height; row++)
    for (let column = 0; column < width; column++) {
      const value = valueAt(column, row)
      if (value !== null) values.push(value)
    }
  const categories = data.categories ?? null
  const classColors = categories ? categoryColors(categories, palette.theme) : []
  const items: LegendItem[] = (categories ?? []).map((category, i) => ({
    color: classColors[i]!,
    label: category.label,
  }))
  const scale = categories
    ? null
    : geoScale({
        values,
        unit,
        bands: query?.bands,
        range: query?.range,
      })
  const categoryAt = (value: number): LegendItem => {
    const item = items[Math.round(value)]
    if (!item) throw new Error(`class index ${value} has no category`)
    return item
  }
  const colorOf = (value: number): string | null =>
    categories ? categoryAt(value).color : scale!.colorOf(value)
  const pixels = new Uint8ClampedArray(width * height * 4)
  for (let row = 0; row < height; row++)
    for (let column = 0; column < width; column++) {
      const value = valueAt(column, row)
      const color = value === null ? null : colorOf(value)
      const rgb = color === null ? null : parseColor(color)
      if (!rgb) continue
      pixels.set([...rgb, 255], (row * width + column) * 4)
    }
  const hint = `${degrees(dx) === degrees(dy) ? degrees(dx) : `${degrees(dx)}° × ${degrees(dy)}`}° cells${
    data.factor > 1 ? `, coarsened ${data.factor}×` : ""
  }`
  return {
    scene: {
      ...emptyScene(),
      rasters: [{ id: "grid", bounds, width, height, pixels, alpha: GRID_OPACITY }],
    },
    bounds,
    legend: {
      name: data.name,
      unit: categories ? undefined : unit,
      scale: scale ? legendScale(scale, unit) : { kind: "categories", items },
      hint,
    },
    defaultOpacity: GRID_OPACITY,
    hover(pick) {
      if (pick.kind !== "cell") return null
      const value = valueAt(pick.column, pick.row)
      if (value === null) return null
      const lon = data.x[columns[pick.column]!]!
      const lat = data.y[rows[pick.row]!]!
      const category = categories ? categoryAt(value) : null
      return {
        kind: "cell",
        name: data.name,
        where: formatLonLat(lon, lat),
        value: categories ? null : hoverValue(value, unit),
        category,
      }
    },
  }
}

function geometryLayer(payload: GeometryPayload, palette: ChartPalette): MapLayer {
  const { data, definition } = payload
  const unit = visibleUnit(payload.unit)
  const query = definition.source === "geometry" ? definition.query : null
  const features = data.features as Feature[]
  const values = features.map((feature) => numberProp(feature, data.value))
  const present = values.filter((v): v is number => v !== null)
  const [west, south, east, north] = data.bbox
  const bounds: Bounds = { west, south, east, north }
  const dimension = data.category ?? TOTAL
  const categoryOf = (feature: Feature): string | null =>
    data.category ? String(feature.properties?.[data.category] ?? "") : null
  const item = (category: string): LegendItem => ({
    color: palette.colorFor(category, dimension),
    label: palette.nameFor(category, dimension),
  })

  let shapeOf: (
    feature: Feature,
    value: number | null,
  ) => Omit<SceneShape, "id" | "geometry" | "alpha">
  let legendItems: LayerLegend["scale"] = null
  let hint: string | null = null
  let defaultOpacity = 1

  if (data.geometry === "polygon") {
    defaultOpacity = POLYGON_OPACITY
    if (data.value) {
      const scale = geoScale({
        values: present,
        unit,
        bands: query?.bands,
        range: query?.range,
      })
      const colorOf = scale.colorOf
      const fillOf = (value: number | null) => {
        const color = value === null ? null : colorOf(value)
        return color === null ? null : parseColor(color)
      }
      legendItems = legendScale(scale, unit)
      const border = parseColor(palette.theme.landBorder)
      shapeOf = (_, value) => ({
        fill: fillOf(value),
        stroke: border,
        widthPx: CHOROPLETH_BORDER_PX,
        radiusPx: 0,
      })
    } else {
      const ink = parseColor(palette.theme.ink)
      shapeOf = () => ({
        fill: null,
        stroke: ink,
        widthPx: MARK_STROKE_PX,
        radiusPx: 0,
      })
    }
  } else if (data.geometry === "point") {
    const largest = values.reduce<number>((m, v) => Math.max(m, Math.abs(v ?? 0)), 0)
    const sized = Boolean(data.value) && largest > 0
    if (data.category) {
      const seen = [...new Set(features.map((f) => categoryOf(f)!))]
      legendItems = { kind: "categories", items: seen.map(item) }
    }
    shapeOf = (feature, value) => ({
      fill: parseColor(palette.colorFor(categoryOf(feature) ?? TOTAL, dimension)),
      stroke: WHITE,
      widthPx: 1,
      radiusPx: sized
        ? Math.max(
            POINT_MIN_RADIUS_PX,
            radiusFor(Math.abs(value ?? 0), largest, POINT_MAX_RADIUS_PX),
          )
        : POINT_RADIUS_PX,
    })
  } else {
    const width = lineWidths(values)
    const stroke = parseColor(palette.colorFor(TOTAL, TOTAL))
    if (data.value) hint = "width by value"
    shapeOf = (_, value) => ({
      fill: null,
      stroke,
      widthPx: width(value),
      radiusPx: 0,
    })
  }

  const shapes: SceneShape[] = features.flatMap((feature, i) =>
    feature.geometry
      ? [
          {
            id: String(i),
            geometry: feature.geometry as GeoJsonGeometry,
            alpha: defaultOpacity,
            ...shapeOf(feature, values[i] ?? null),
          },
        ]
      : [],
  )
  return {
    scene: { ...emptyScene(), shapes },
    bounds,
    legend: { name: data.name, unit, scale: legendItems, hint },
    defaultOpacity,
    hover(pick) {
      if (pick.kind !== "shape") return null
      const i = Number(pick.id)
      const feature = features[i]
      if (!feature) return null
      const category = categoryOf(feature)
      const value = values[i] ?? null
      return {
        kind: "feature",
        name: nameOf(feature, i),
        category: category === null ? null : item(category),
        value: data.value ? hoverValue(value, unit) : null,
      }
    },
  }
}

function geoLayer(payload: GeoPayload, palette: ChartPalette): MapLayer {
  const { data } = payload
  const unit = visibleUnit(payload.unit)
  const totals = data.pies.map((pie) => pie.slices.reduce((sum, slice) => sum + slice.value, 0))
  const largest = Math.max(...totals)
  const rgb = (color: string): Rgb => parseColor(color) ?? WHITE
  const surface = rgb(palette.theme.surface)
  const item = (carrier: string): LegendItem => ({
    color: palette.colorFor(carrier, "carrier"),
    label: palette.nameFor(carrier, "carrier"),
  })
  const points: ScenePoint[] = data.pies.map((pie, i) => ({
    id: pie.bus,
    position: [pie.lon, pie.lat],
    radiusPx: pieRadius(totals[i]!, largest),
    fill: surface,
    wedges: pie.slices.map((slice) => ({
      value: slice.value,
      color: rgb(palette.colorFor(slice.carrier, "carrier")),
    })),
    alpha: 1,
    ring: false,
  }))
  const carriers = [...new Set(data.pies.flatMap((pie) => pie.slices.map((s) => s.carrier)))]
  const [west, south, east, north] = pieBbox(data.pies)
  return {
    scene: { ...emptyScene(), points },
    bounds: { west, south, east, north },
    legend: {
      name: "Capacity",
      unit,
      scale: { kind: "categories", items: carriers.map(item) },
      hint: null,
    },
    defaultOpacity: 1,
    hover(pick) {
      if (pick.kind !== "point") return null
      const i = data.pies.findIndex((pie) => pie.bus === pick.id)
      const pie = data.pies[i]
      if (!pie) return null
      return {
        kind: "pie",
        name: pie.bus,
        where: formatLonLat(pie.lon, pie.lat),
        total: hoverValue(totals[i]!, unit),
        slices: pie.slices.map((slice) => ({
          item: item(slice.carrier),
          value: hoverValue(slice.value, unit),
        })),
      }
    },
  }
}

export function inputLayer(payload: MapPayload, palette: ChartPalette): MapLayer {
  switch (payload.data.kind) {
    case "grid":
      return gridLayer(payload as GridPayload, palette)
    case "geometry":
      return geometryLayer(payload as GeometryPayload, palette)
    default:
      return geoLayer(payload as GeoPayload, palette)
  }
}

/** `scene` with `alpha` on every raster, shape and point; the pixel buffers are shared. */
export function withOpacity(scene: Scene, alpha: number): Scene {
  return {
    ...scene,
    rasters: scene.rasters.map((raster) => ({ ...raster, alpha })),
    shapes: scene.shapes.map((shape) => ({ ...shape, alpha })),
    points: scene.points.map((point) => ({ ...point, alpha })),
  }
}

/** A map payload as a layer, styled as the chart renders it. */
export const mapLayer = (payload: MapPayload, isDark: boolean): MapLayer =>
  inputLayer(payload, chartPalette(payload, isDark))
