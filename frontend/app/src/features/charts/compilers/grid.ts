/** Gridded input files: one rectangle per cell on a map frame, coloured by value through the scale. */
import type { CustomSeriesOption, CustomSeriesRenderItem, VisualMapComponentOption } from "echarts"
import type { ChartTheme } from "@/lib/registry/chart-tokens"
import { clampHeight } from "./axes"
import { frameMap, geoComponent, pieceScale, valueScale, visibleUnit } from "./maps"
import { applyTheme } from "./theme"
import { escapeHtml, formatLonLat, formatValue, itemTooltip, numberAt } from "./tooltip"
import type { Compiler, GridData } from "./types"

const HEIGHT = 480

/** The distance between neighbouring coordinates, the bbox span for a lone one. */
export function cellStep(coords: number[], span: number): number {
  return coords.length > 1 ? (coords[coords.length - 1]! - coords[0]!) / (coords.length - 1) : span
}

/** Each class's colour: its own, else the theme's categorical palette by class index. */
export function categoryColors(
  categories: readonly { color?: string | null }[],
  theme: Pick<ChartTheme, "categorical">,
): string[] {
  const palette = theme.categorical
  return categories.map((category, i) => category.color ?? palette[i % palette.length]!)
}

export const compileGrid: Compiler<"grid"> = (payload, options) => {
  const { data, definition } = payload
  const { style } = options
  const unit = visibleUnit(payload.unit)
  const query = definition.source === "grid" ? definition.query : null
  const cells: [number, number, number][] = []
  data.values.forEach((row, j) =>
    row.forEach((value, i) => {
      if (value !== null && Number.isFinite(value)) cells.push([data.x[i]!, data.y[j]!, value])
    }),
  )
  const [west, south, east, north] = data.bbox
  const halfX = Math.abs(cellStep(data.x, east - west)) / 2
  const halfY = Math.abs(cellStep(data.y, north - south)) / 2
  // Fit the view to the cell edges: a raster's cells can reach past its window bbox.
  const fit: GridData = {
    ...data,
    bbox: [
      Math.min(west, Math.min(...data.x) - halfX),
      Math.min(south, Math.min(...data.y) - halfY),
      Math.max(east, Math.max(...data.x) + halfX),
      Math.max(north, Math.max(...data.y) + halfY),
    ],
  }
  const categories = data.categories ?? null
  const colors = categories ? categoryColors(categories, style.theme) : []
  const scale: { visualMap: VisualMapComponentOption; reserve: number } = categories
    ? pieceScale(
        categories.map((category, i) => ({ value: i, label: category.label, color: colors[i]! })),
        style.theme,
        2,
      )
    : valueScale({
        values: cells.map((cell) => cell[2]),
        unit,
        bands: query?.bands,
        range: query?.range,
        theme: style.theme,
        dimension: 2,
      })
  const renderItem: CustomSeriesRenderItem = (_params, api) => {
    const x = api.value(0) as number
    const y = api.value(1) as number
    const a = api.coord([x - halfX, y - halfY])
    const b = api.coord([x + halfX, y + halfY])
    return {
      type: "rect",
      shape: {
        x: Math.min(a[0]!, b[0]!),
        y: Math.min(a[1]!, b[1]!),
        width: Math.abs(b[0]! - a[0]!),
        height: Math.abs(b[1]! - a[1]!),
      },
      style: { fill: api.visual("color") as string },
    }
  }
  const { map, maps, basemap } = frameMap(data)
  const series: CustomSeriesOption = {
    type: "custom",
    coordinateSystem: "geo",
    renderItem,
    data: cells,
    encode: { x: 0, y: 1, tooltip: 2 },
    dimensions: ["lon", "lat", "value"],
    silent: false,
  }
  const option = applyTheme(
    {
      geo: geoComponent(fit, map, style.theme, scale.reserve),
      visualMap: scale.visualMap,
      tooltip: itemTooltip((p) => {
        const [lon, lat] = Array.isArray(p.value) ? p.value : []
        const where = formatLonLat(Number(lon), Number(lat))
        if (categories) {
          const index = numberAt(p, 2)
          const category = index === null ? undefined : categories[index]
          if (!category) throw new Error(`class index ${index} has no category`)
          return `${escapeHtml(where)} ${escapeHtml(category.label)}`
        }
        return `${escapeHtml(where)} ${formatValue(numberAt(p, 2), unit)}`
      }, style.theme),
      series,
    },
    style.theme,
  )
  return {
    option,
    height: options.height ?? clampHeight(HEIGHT) + scale.reserve,
    maps,
    basemap,
  }
}
