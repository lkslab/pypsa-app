/** The dots form: a row per group, a dot per member, a range line between the extremes. */
import type { MarkLineComponentOption, ScatterSeriesOption } from "echarts"
import { categoryAxis, clampHeight, grid, valueAxis } from "./axes"
import { CHANGE, memberIds, NETWORK, type CompareKnobs } from "./compare"
import { axisScale } from "../format"
import { houseLegend } from "./legend"
import { columnIndex, distinct, finite, label, ordered, TOTAL, VALUE } from "./series"
import { applyTheme, INK, markLineStyle } from "./theme"
import {
  changeLine,
  escapeHtml,
  formatValue,
  itemTooltip,
  referenceTooltip,
  numberAt,
} from "./tooltip"
import type { Compiled, Encoding, CompileOptions, TablePayload } from "./types"

const ROW_PX = 26
const CHROME_PX = 90
const DOT_PX = 12

export function compileCompareDots(
  payload: TablePayload,
  knobs: CompareKnobs,
  options: CompileOptions,
): Compiled {
  const { data, unit } = payload
  const { palette, width } = options
  const theme = palette.theme
  const enc: Encoding = data.encoding
  const groupColumn = enc.x ?? NETWORK
  const groupDim = enc.x ?? TOTAL
  const changing = knobs.relative === "change" || knobs.relative === "percent_change"
  const drawn = columnIndex(data, changing && data.columns.includes(CHANGE) ? CHANGE : VALUE)
  const network = columnIndex(data, NETWORK)
  const group = columnIndex(data, groupColumn)
  const groups = ordered(distinct(data, groupColumn), enc.x ? enc.x_order : undefined)
  const members = memberIds(payload)
  const reference = referenceTooltip(payload, palette)
  const extents = new Map<string, [number, number]>()
  const series = members.map((member): ScatterSeriesOption => {
    const points: [number, string][] = []
    for (const row of data.rows) {
      const x = finite(row[drawn])
      if (label(row[network]) !== member || x === null) continue
      const name = label(row[group])
      points.push([x, name])
      const seen = extents.get(name)
      extents.set(name, seen ? [Math.min(seen[0], x), Math.max(seen[1], x)] : [x, x])
    }
    return {
      type: "scatter",
      name: member,
      symbolSize: DOT_PX,
      itemStyle: {
        color: palette.colorFor(member, NETWORK),
        // A surface ring keeps coincident dots apart.
        borderColor: theme.surface,
        borderWidth: INK.halo,
      },
      emphasis: { focus: "series" },
      data: points,
    }
  })
  const ranges: MarkLineComponentOption["data"] = []
  for (const name of groups) {
    const extent = extents.get(name)
    if (extent && extent[0] < extent[1])
      ranges.push([{ coord: [extent[0], name] }, { coord: [extent[1], name] }])
  }
  if (changing) ranges.push({ xAxis: 0 })
  // A point-less series keeps the lines under the dots and out of the legend.
  series.unshift({
    type: "scatter",
    name: "range",
    silent: true,
    z: 1,
    data: [],
    markLine: { ...markLineStyle(theme), label: { show: false }, data: ranges },
  })
  const magnitude = Math.max(0, ...[...extents.values()].flat().map(Math.abs))
  const scale = axisScale(magnitude, unit)
  const legend = houseLegend(members, (id) => palette.nameFor(id, NETWORK), width, theme)
  const category = categoryAxis(groups, theme, {
    horizontal: true,
    label: (id) => palette.nameFor(id, groupDim),
  })
  const option = applyTheme(
    {
      grid: grid({ horizontal: true, legendHeight: legend.height }),
      xAxis: valueAxis(scale, theme, { horizontal: true }),
      yAxis: category,
      ...(legend.legend && { legend: legend.legend }),
      tooltip: itemTooltip((p) => {
        if (p.seriesName === "range") return ""
        const value = Array.isArray(p.value) ? p.value : []
        const name = typeof value[1] === "string" ? value[1] : ""
        const member = p.seriesName ?? ""
        const head = escapeHtml(
          `${palette.nameFor(member, NETWORK)} · ${palette.nameFor(name, groupDim)}`,
        )
        const line = `${head} ${formatValue(numberAt(p, 0), unit)}`
        const found = changing ? null : reference?.changeFor(member, name)
        return found && reference
          ? `${line}<br>${changeLine(found.change, found.percent, unit, reference.name)}`
          : line
      }, theme),
      series,
    },
    theme,
  )
  return {
    option,
    height: options.height ?? clampHeight(CHROME_PX + ROW_PX * groups.length + legend.height),
  }
}
