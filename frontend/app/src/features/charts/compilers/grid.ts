/** Gridded input files: one rectangle per cell on a map frame, coloured by value through the scale. */
import type { CustomSeriesOption, CustomSeriesRenderItem } from "echarts"
import { clampHeight } from "./axes"
import { frameMap, geoComponent, valueScale, visibleUnit } from "./maps"
import { applyTheme } from "./theme"
import { escapeHtml, formatValue, itemTooltip, numberAt } from "./tooltip"
import type { Compiler } from "./types"

const HEIGHT = 480

/** The distance between neighbouring coordinates, the bbox span for a lone one. */
function step(coords: number[], span: number): number {
  return coords.length > 1 ? (coords[coords.length - 1]! - coords[0]!) / (coords.length - 1) : span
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
  const halfX = Math.abs(step(data.x, east - west)) / 2
  const halfY = Math.abs(step(data.y, north - south)) / 2
  const scale = valueScale({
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
      geo: geoComponent(data, map, style.theme, scale.reserve),
      visualMap: scale.visualMap,
      tooltip: itemTooltip((p) => {
        const [lon, lat] = Array.isArray(p.value) ? p.value : []
        const east = Number(lon)
        const north = Number(lat)
        const where = `${Math.abs(east).toFixed(2)}°${east < 0 ? "W" : "E"}, ${Math.abs(north).toFixed(2)}°${north < 0 ? "S" : "N"}`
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
