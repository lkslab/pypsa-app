/** Pies on a map: one pie of capacity by carrier at every located bus, over the basemap the payload names (registered by the caller). */
import type { GeoComponentOption, PieSeriesOption } from "echarts"
import { radiusFor } from "@/components/map"
import { clampHeight } from "./axes"
import { formatShare } from "./format"
import { houseLegend } from "./legend"
import { applyTheme, INK, landStyle } from "./theme"
import { escapeHtml, formatValue, itemTooltip, numberAt } from "./tooltip"
import type { Compiled, CompileOptions, PayloadOf } from "./types"

const HEIGHT = 480
const MIN_RADIUS = 6
export const CAPACITY_MAX_RADIUS_PX = 28
const MIN_PAD_LON = 1.5
const MIN_PAD_LAT = 1
const PAD_SHARE = 0.15
const INSET = 8

const floor2 = (value: number) => Math.floor(value * 100) / 100
const ceil2 = (value: number) => Math.ceil(value * 100) / 100

/** `boundingCoords` framing the buses with a margin, not the whole outline. */
function bounds(pies: PayloadOf<"geo">["data"]["pies"]): number[][] {
  const lons = pies.map((pie) => pie.lon)
  const lats = pies.map((pie) => pie.lat)
  const padLon = Math.max(MIN_PAD_LON, (Math.max(...lons) - Math.min(...lons)) * PAD_SHARE)
  const padLat = Math.max(MIN_PAD_LAT, (Math.max(...lats) - Math.min(...lats)) * PAD_SHARE)
  return [
    [floor2(Math.min(...lons) - padLon), ceil2(Math.max(...lats) + padLat)],
    [ceil2(Math.max(...lons) + padLon), floor2(Math.min(...lats) - padLat)],
  ]
}

export function compileCapacityMap(payload: PayloadOf<"geo">, options: CompileOptions): Compiled {
  const { data, unit } = payload
  const { style, width } = options
  const totals = data.pies.map((pie) => pie.slices.reduce((sum, slice) => sum + slice.value, 0))
  const largest = Math.max(...totals)
  if (!(largest > 0)) throw new Error("every bus has zero capacity; nothing to draw")
  const carriers = [
    ...new Set(data.pies.flatMap((pie) => pie.slices.map((slice) => slice.carrier))),
  ]
  const legend = houseLegend(
    carriers,
    (carrier) => style.nameFor(carrier, "carrier"),
    width,
    style.theme,
  )
  const series = data.pies.map((pie, i): PieSeriesOption => ({
    type: "pie",
    name: pie.bus,
    coordinateSystem: "geo",
    center: [pie.lon, pie.lat],
    radius: Math.max(MIN_RADIUS, radiusFor(totals[i]!, largest, CAPACITY_MAX_RADIUS_PX)),
    label: { show: false },
    labelLine: { show: false },
    emphasis: { scale: false },
    data: pie.slices.map((slice) => ({
      name: slice.carrier,
      value: slice.value,
      itemStyle: {
        color: style.colorFor(slice.carrier, "carrier"),
        borderColor: style.theme.ink,
        borderWidth: INK.mark,
      },
    })),
  }))
  const geo: GeoComponentOption = {
    map: data.basemap,
    roam: false,
    boundingCoords: bounds(data.pies),
    left: INSET,
    right: INSET,
    top: INSET,
    bottom: INSET + legend.height,
    emphasis: { disabled: true },
    select: { disabled: true },
    itemStyle: landStyle(style.theme),
  }
  const option = applyTheme(
    {
      // Backed by the surface so legend text never sits on land, whatever the geo box does.
      ...(legend.legend && {
        legend: {
          ...legend.legend,
          left: INSET,
          bottom: INSET,
          backgroundColor: style.theme.surface,
        },
      }),
      tooltip: itemTooltip((p) => {
        const who = escapeHtml(`${p.seriesName ?? ""} · ${style.nameFor(p.name, "carrier")}`)
        const share = p.percent == null ? "" : ` ${formatShare(p.percent)}`
        return `${who} ${formatValue(numberAt(p, 0), unit)}${share}`
      }, style.theme),
      geo,
      series,
    },
    style.theme,
  )
  return { option, height: options.height ?? clampHeight(HEIGHT) + legend.height }
}
