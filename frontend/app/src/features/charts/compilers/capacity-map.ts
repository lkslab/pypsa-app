/** Pies on a map: one pie of capacity by carrier at every located bus, over the basemap its bounds pick. */
import type { PieSeriesOption } from "echarts"
import { clampHeight } from "./axes"
import { formatShare } from "../format"
import { pieBbox, pieExtent, pieRadius } from "../geo-style"
import { houseLegend } from "./legend"
import { frameMap, geoComponent } from "./maps"
import { applyTheme, INK } from "./theme"
import { escapeHtml, formatValue, itemTooltip, numberAt } from "./tooltip"
import type { Compiled, CompileOptions, PayloadOf } from "./types"

const HEIGHT = 480

export function compileCapacityMap(payload: PayloadOf<"geo">, options: CompileOptions): Compiled {
  const { data, unit } = payload
  const { palette, width } = options
  const totals = data.pies.map((pie) => pie.slices.reduce((sum, slice) => sum + slice.value, 0))
  const largest = Math.max(...totals)
  if (!(largest > 0)) throw new Error("every bus has zero capacity; nothing to draw")
  const carriers = [
    ...new Set(data.pies.flatMap((pie) => pie.slices.map((slice) => slice.carrier))),
  ]
  const legend = houseLegend(
    carriers,
    (carrier) => palette.nameFor(carrier, "carrier"),
    width,
    palette.theme,
  )
  const series = data.pies.map((pie, i): PieSeriesOption => ({
    type: "pie",
    name: pie.bus,
    coordinateSystem: "geo",
    center: [pie.lon, pie.lat],
    radius: pieRadius(totals[i]!, largest),
    label: { show: false },
    labelLine: { show: false },
    emphasis: { scale: false },
    data: pie.slices.map((slice) => ({
      name: slice.carrier,
      value: slice.value,
      itemStyle: {
        color: palette.colorFor(slice.carrier, "carrier"),
        borderColor: palette.theme.ink,
        borderWidth: INK.mark,
      },
    })),
  }))
  const bbox = pieBbox(data.pies)
  const { map, maps, basemap } = frameMap({ bbox, extent: pieExtent(data.pies) })
  const option = applyTheme(
    {
      // Backed by the surface so legend text never sits on land, whatever the geo box does.
      ...(legend.legend && {
        legend: {
          ...legend.legend,
          backgroundColor: palette.theme.surface,
        },
      }),
      tooltip: itemTooltip((p) => {
        const who = escapeHtml(`${p.seriesName ?? ""} · ${palette.nameFor(p.name, "carrier")}`)
        const share = p.percent == null ? "" : ` ${formatShare(p.percent)}`
        return `${who} ${formatValue(numberAt(p, 0), unit)}${share}`
      }, palette.theme),
      geo: geoComponent(bbox, map, palette.theme, legend.height),
      series,
    },
    palette.theme,
  )
  return { option, height: options.height ?? clampHeight(HEIGHT) + legend.height, maps, basemap }
}
