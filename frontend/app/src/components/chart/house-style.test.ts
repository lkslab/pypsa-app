import { describe, expect, it } from "vitest"
import type { ChartTheme } from "./figure-spec"
import {
  AMOUNT_SIZE,
  applyHouseStyle,
  CHART_FONT,
  CORNER_RADIUS,
  EDGE,
  EMPHASIS,
  FONT_SIZE,
  GROUP_WASH,
  GROUND_INK,
  GROUND_STEEL,
  HALO,
  HOUSE_DEFAULTS,
  HUB_RING,
  MARK,
  OUTLINE,
  SANKEY_BLUR_OPACITY,
  SEAM,
  SECTOR_FILL,
  SECTOR_STROKE,
  STACK_FILL,
  textWidth,
} from "./house-style"
import { tinted } from "./sankey-returns"

const theme: ChartTheme = {
  categorical: ["#111111"],
  sequential: ["#000000", "#ffffff"],
  diverging: ["#000000", "#ffffff"],
  ink: "#1f2a36",
  muted: "#4a5866",
  grid: "#e8edf1",
  axis: "#9aa9b7",
  land: "#eeeeee",
  landBorder: "#bbbbbb",
  surface: "#ffffff",
  steel: "#9aa9b7",
  steelLight: "#c9d3dc",
  pale: "#e8edf1",
  accents: ["#2563a6"],
  sectors: { Power: "#2563a6", Heat: "#c0392b", Other: "#c9d3dc" },
}

type Obj = Record<string, unknown>

describe("applyHouseStyle", () => {
  it("sets the font and ink on the option and keeps HOUSE_DEFAULTS in step", () => {
    const option: Obj = { series: [] }
    applyHouseStyle(option, theme)
    expect(option.textStyle).toEqual({ fontFamily: CHART_FONT, fontSize: FONT_SIZE, color: theme.ink })
    expect(HOUSE_DEFAULTS.textStyle).toEqual({ fontFamily: CHART_FONT, fontSize: FONT_SIZE })
  })

  it("grounds a broken axis' gap in the card colour, never the theme's solid grey", () => {
    const option: Obj = {
      yAxis: [{ type: "value", breaks: [{ start: 1, end: 159, gap: "6%" }] }, { type: "value" }],
      series: [],
    }
    applyHouseStyle(option, theme)
    const [broken, whole] = option.yAxis as Obj[]
    expect((broken.breakArea as { itemStyle: Obj }).itemStyle).toMatchObject({ color: theme.surface, borderType: "dashed" })
    expect(whole.breakArea).toBeUndefined()
  })

  it("gives the value axis the pale grid and the category axis the ink spine", () => {
    const option: Obj = {
      xAxis: { type: "category", data: ["a"], axisLabel: { interval: 0, width: 56 }, axisTick: { alignWithLabel: true } },
      yAxis: { type: "value", name: "MW", splitLine: { lineStyle: { opacity: 0.4 } } },
      series: [],
    }
    applyHouseStyle(option, theme)
    const x = option.xAxis as Obj
    const y = option.yAxis as Obj
    expect(x.axisLine).toEqual({ show: true, lineStyle: { color: theme.ink, width: OUTLINE } })
    expect(x.axisTick).toMatchObject({ show: true, alignWithLabel: true, lineStyle: { color: theme.steel } })
    expect(x.splitLine).toEqual({ show: false })
    // the compiler's label layout survives, only the type and colour are the house's
    expect(x.axisLabel).toMatchObject({ interval: 0, width: 56, color: theme.muted, fontFamily: CHART_FONT })
    expect(y.axisLine).toEqual({ show: false })
    expect(y.axisTick).toEqual({ show: false })
    expect(y.splitLine).toEqual({ show: true, lineStyle: { color: theme.pale, width: SEAM, type: "solid" } })
    expect(y.nameTextStyle).toMatchObject({ color: theme.muted })
  })

  it("draws legends as ink-outlined squares and titles in medium weight", () => {
    const option: Obj = { legend: { bottom: 0, data: ["a"] }, title: [{ text: "panel", left: "0%" }], series: [] }
    applyHouseStyle(option, theme)
    const legend = option.legend as Obj
    expect(legend).toMatchObject({ icon: "rect", itemWidth: 10, itemHeight: 10, bottom: 0, data: ["a"] })
    expect(legend.itemStyle).toEqual({ borderColor: theme.ink, borderWidth: 1 })
    const [title] = option.title as Obj[]
    expect(title.left).toBe("0%")
    expect(title.textStyle).toMatchObject({ color: theme.ink, fontWeight: EMPHASIS, fontFamily: CHART_FONT })
  })

  it("edges and softens bars like sankey nodes, thin and square inside a stack, and never touches their fill", () => {
    const option: Obj = {
      series: [
        { type: "bar", name: "a", itemStyle: { color: "#123456" } },
        { type: "bar", name: "b", stack: "total", itemStyle: { color: "#654321" } },
      ],
    }
    applyHouseStyle(option, theme)
    const [plain, stacked] = option.series as Obj[]
    expect(plain.itemStyle).toEqual({ color: "#123456", borderColor: theme.ink, borderWidth: EDGE, borderRadius: CORNER_RADIUS })
    expect(stacked.itemStyle).toEqual({ color: "#654321", borderColor: theme.ink, borderWidth: SEAM, borderRadius: 0 })
    expect(EDGE).toBeGreaterThan(MARK)
  })

  it("styles a sankey's nodes, links and labels and keeps the compiler's label layout", () => {
    const option: Obj = {
      tooltip: { trigger: "item", formatter: "{b}" },
      series: [
        {
          type: "sankey",
          data: [{ name: "AC", itemStyle: { color: "#abcdef" } }],
          links: [],
          emphasis: { focus: "adjacency" },
          label: { overflow: "truncate", width: 120 },
        },
      ],
    }
    applyHouseStyle(option, theme)
    const [sankey] = option.series as Obj[]
    expect(sankey).toMatchObject({ nodeWidth: 12, nodeGap: 12 })
    expect(sankey.itemStyle).toEqual({ borderColor: theme.ink, borderWidth: MARK, borderRadius: 2 })
    expect(sankey.lineStyle).toEqual({ opacity: 0.55, curveness: 0.5 })
    expect(sankey.labelLayout).toEqual({ hideOverlap: true })
    // on hover the whole name on a page-ground card with an ink edge, the compiler's focus kept
    expect(sankey.emphasis).toEqual({
      focus: "adjacency",
      label: {
        show: true,
        overflow: "none",
        backgroundColor: theme.surface,
        borderColor: theme.ink,
        borderWidth: MARK,
        borderRadius: 2,
        padding: [2, 5],
      },
    })
    expect(sankey.returnStyle).toEqual({ ink: theme.ink, surface: theme.surface, fontFamily: CHART_FONT, fontSize: FONT_SIZE, blur: SANKEY_BLUR_OPACITY })
    // the name in ink over a page-ground halo, the amount row smaller and muted under the same halo
    const halo = { textBorderColor: theme.surface, textBorderWidth: HALO }
    expect(sankey.label).toEqual({
      overflow: "truncate",
      width: 120,
      fontFamily: CHART_FONT,
      fontSize: FONT_SIZE,
      color: theme.ink,
      ...halo,
      rich: { amount: { fontFamily: CHART_FONT, fontSize: AMOUNT_SIZE, color: theme.muted, ...halo } },
    })
    expect((sankey.data as Obj[])[0].itemStyle).toEqual({ color: "#abcdef" })
    expect(option.tooltip).toMatchObject({ trigger: "item", formatter: "{b}", backgroundColor: theme.surface, borderColor: theme.steelLight })
  })

  it("grounds a lone bar series on a strip at zero, labels its bars and drops the category spine", () => {
    const option: Obj = {
      xAxis: { type: "category", data: ["a", "b", "c"] },
      yAxis: { type: "value", name: "t_co2" },
      series: [{ type: "bar", name: "total", data: [{ name: "a", value: 5 }, { name: "b", value: -2 }, 3] }],
    }
    applyHouseStyle(option, theme)
    const [bars] = option.series as Obj[]
    expect(bars.markLine).toEqual({
      silent: true,
      symbol: "none",
      animation: false,
      label: { show: false },
      lineStyle: { type: "solid" },
      data: [
        { yAxis: 0, lineStyle: { color: theme.ink, width: GROUND_INK } },
        { yAxis: 0, lineStyle: { color: theme.steelLight, width: GROUND_STEEL } },
      ],
    })
    expect(bars.label).toEqual({ show: true, position: "top", fontFamily: CHART_FONT, fontSize: AMOUNT_SIZE, color: theme.muted })
    expect(bars.labelLayout).toEqual({ hideOverlap: true })
    // a negative bar prints its value past its lower end; the others keep their items as they were
    expect(bars.data).toEqual([{ name: "a", value: 5 }, { name: "b", value: -2, label: { position: "bottom" } }, 3])
    expect((option.xAxis as Obj).axisLine).toEqual({ show: false })
    expect((option.yAxis as Obj).axisLine).toEqual({ show: false })
  })

  it("lays the strip and labels along x on horizontal bars", () => {
    const option: Obj = {
      xAxis: { type: "value", name: "MWh" },
      yAxis: { type: "category", data: ["a"], inverse: true },
      series: [{ type: "bar", name: "total", data: [-4] }],
    }
    applyHouseStyle(option, theme)
    const [bars] = option.series as Obj[]
    expect((bars.markLine as { data: Obj[] }).data.map((d) => d.xAxis)).toEqual([0, 0])
    expect(bars.label).toMatchObject({ show: true, position: "right" })
    expect(bars.data).toEqual([{ value: -4, label: { position: "left" } }])
    expect((option.yAxis as Obj).axisLine).toEqual({ show: false })
    expect((option.xAxis as Obj).axisLine).toEqual({ show: false })
  })

  it("labels no bar of a stack or of several series on one grid, and grounds each grid once", () => {
    const option: Obj = {
      xAxis: [{ type: "category", data: ["a"] }, { type: "category", data: ["a"], gridIndex: 1 }],
      yAxis: [{ type: "value" }, { type: "value", gridIndex: 1 }],
      series: [
        { type: "bar", name: "x", stack: "total-0", data: [1] },
        { type: "bar", name: "y", stack: "total-0", data: [2] },
        { type: "bar", name: "x", data: [1], xAxisIndex: 1, yAxisIndex: 1 },
        { type: "bar", name: "y", data: [2], xAxisIndex: 1, yAxisIndex: 1 },
      ],
    }
    applyHouseStyle(option, theme)
    const series = option.series as Obj[]
    expect(series.map((s) => s.markLine !== undefined)).toEqual([true, false, true, false])
    expect(series.map((s) => s.label)).toEqual([undefined, undefined, undefined, undefined])
    expect((option.xAxis as Obj[]).map((a) => a.axisLine)).toEqual([{ show: false }, { show: false }])
  })

  it("draws a graph in its sector hue: ringed hubs, tinted and edged components, hazy edges, the region style", () => {
    const option: Obj = {
      series: [
        {
          type: "graph",
          data: [
            { name: "AC", kind: "bus", itemStyle: { color: "#2563a6" }, label: { fontSize: 12, fontWeight: "bold", position: "left" } },
            { name: "wind", kind: "generator", itemStyle: { color: "#2563a6" } },
            { name: "​0", kind: "frame", symbolSize: 0 },
          ],
          links: [],
          sectors: [{ name: "Power", cx: 1, cy: 2, rx: 3, ry: 4 }],
          label: { show: true, position: "right", fontSize: 10 },
          emphasis: { focus: "adjacency", lineStyle: { width: 3 } },
        },
      ],
    }
    applyHouseStyle(option, theme)
    const [graph] = option.series as Obj[]
    const halo = { textBorderColor: theme.surface, textBorderWidth: HALO }
    expect(graph.label).toEqual({ show: true, position: "right", fontFamily: CHART_FONT, fontSize: FONT_SIZE, color: theme.muted, ...halo })
    expect(graph.lineStyle).toEqual({ opacity: 0.45, width: EDGE, curveness: 0.25 })
    expect(graph.edgeSymbolSize).toBe(6)
    expect(graph.emphasis).toEqual({ focus: "adjacency", lineStyle: { width: EDGE * 2 } })
    const [hub, component, frame] = graph.data as Obj[]
    expect(hub.itemStyle).toEqual({ color: "#2563a6", borderColor: theme.surface, borderWidth: HUB_RING })
    // the hub's name a step larger and in medium weight, its compiler-set side kept
    expect(hub.label).toEqual({ position: "left", fontFamily: CHART_FONT, fontSize: FONT_SIZE + 1, fontWeight: EMPHASIS, color: theme.ink, ...halo })
    // a component edged in its own sector hue, not the ink
    expect(component.itemStyle).toEqual({ color: tinted("#2563a6", theme.surface), borderColor: "#2563a6", borderWidth: MARK })
    expect(frame).toEqual({ name: "​0", kind: "frame", symbolSize: 0 })
    expect(graph.sectors).toEqual([{ name: "Power", cx: 1, cy: 2, rx: 3, ry: 4 }])
    expect(graph.sectorStyle).toEqual({
      ink: theme.ink,
      surface: theme.surface,
      fontFamily: CHART_FONT,
      fontSize: FONT_SIZE,
      fontWeight: EMPHASIS,
      fillOpacity: SECTOR_FILL,
      strokeOpacity: SECTOR_STROKE,
    })
  })

  it("estimates text width glyph by glyph, capitals and m/w wide, i/l and points narrow", () => {
    expect(textWidth("", 11)).toBe(0)
    expect(textWidth("AC", 11)).toBe(Math.ceil(2 * 0.74 * 11))
    expect(textWidth("ill", 11)).toBeLessThan(textWidth("www", 11) / 2)
    // mixed case lands a little over Plex Sans' measured 0.47 em average (139 px here)
    const name = "Urban central air heat pump"
    expect(textWidth(name, 11)).toBe(142)
  })
})

describe("stacked areas", () => {
  it("fills a stacked band near opaque with a page-ground seam, and leaves an own fill alone", () => {
    const option: Obj = {
      series: [
        { type: "line", name: "solar", stack: "total", areaStyle: {}, lineStyle: { color: "#ffcc00" } },
        { type: "line", name: "band", stack: "power", areaStyle: { opacity: 0.15 }, lineStyle: { width: 0 } },
        { type: "line", name: "price", lineStyle: { color: "#123456" } },
      ],
    }
    applyHouseStyle(option, theme)
    const [solar, band, price] = option.series as Obj[]
    expect(solar.areaStyle).toEqual({ opacity: STACK_FILL })
    expect(solar.lineStyle).toEqual({ color: theme.surface, width: SEAM })
    expect(band.areaStyle).toEqual({ opacity: 0.15 })
    expect(band.lineStyle).toEqual({ width: 0 })
    expect(price.lineStyle).toEqual({ color: "#123456" })
  })
})

describe("treemaps", () => {
  it("rounds the cells, washes a group in its colour and letters the cells top left", () => {
    const option: Obj = {
      series: [
        {
          type: "treemap",
          data: [{ name: "Power", itemStyle: { color: "#2563a6" }, children: [{ name: "wind", itemStyle: { color: "#235ebc" } }] }],
        },
      ],
    }
    applyHouseStyle(option, theme)
    const [series] = option.series as Obj[]
    const [group] = series.data as Obj[]
    const [leaf] = group.children as Obj[]
    const wash = (group.itemStyle as Obj).color
    expect(wash).not.toBe("#2563a6")
    expect(group.itemStyle).toMatchObject({ borderColor: wash, borderRadius: 5 })
    expect(leaf.itemStyle).toEqual({ color: "#235ebc", borderRadius: 3 })
    expect(series.label).toMatchObject({ position: "insideTopLeft", fontWeight: EMPHASIS })
    expect((series.upperLabel as { rich: { share: Obj } }).rich.share).toMatchObject({ color: theme.muted })
    expect(GROUP_WASH).toBeGreaterThan(0.5)
  })
})

describe("mark lines and sliders", () => {
  it("dashes a carried mark line thin with a muted inside-end label and keeps its line type", () => {
    const option: Obj = {
      series: [{ type: "line", name: "AC", markLine: { data: [{ yAxis: 54, name: "mean", lineStyle: { type: "dashed" } }] } }],
    }
    applyHouseStyle(option, theme)
    const marks = (option.series as Obj[])[0].markLine as Obj
    expect(marks).toMatchObject({ symbol: "none", silent: true, animation: false, lineStyle: { width: MARK } })
    expect(marks.label).toMatchObject({ position: "insideEndTop", color: theme.muted, fontSize: AMOUNT_SIZE, textBorderColor: theme.surface, textBorderWidth: HALO })
    expect((marks.data as Obj[])[0].lineStyle).toEqual({ type: "dashed" })
  })

  it("merges the ground strip into a bar's own mark line instead of replacing it", () => {
    const option: Obj = {
      xAxis: { type: "category", data: ["a"] },
      yAxis: { type: "value" },
      series: [{ type: "bar", name: "cost", data: [1], markLine: { data: [{ yAxis: 0.5, name: "cap" }] } }],
    }
    applyHouseStyle(option, theme)
    const marks = (option.series as Obj[])[0].markLine as { data: Obj[] }
    expect(marks.data).toHaveLength(3)
    expect(marks.data[0].lineStyle).toMatchObject({ color: theme.ink, width: GROUND_INK })
    expect(marks.data[2]).toMatchObject({ yAxis: 0.5, name: "cap" })
  })

  it("themes a slider from the tokens, a type-less entry too, and leaves an inside zoom alone", () => {
    const option: Obj = { dataZoom: [{ type: "slider" }, { start: 0, end: 50 }, { type: "inside" }], series: [] }
    applyHouseStyle(option, theme)
    const [slider, untyped, inside] = option.dataZoom as Obj[]
    for (const zoom of [slider, untyped]) {
      expect(zoom.fillerColor).toBe(tinted(theme.steel, theme.surface))
      expect(zoom.borderColor).toBe(theme.steelLight)
      expect(zoom.handleStyle).toEqual({ color: theme.surface, borderColor: theme.ink, borderWidth: MARK })
      expect(zoom.dataBackground).toMatchObject({ lineStyle: { color: theme.steel } })
    }
    expect(inside.fillerColor).toBeUndefined()
  })
})
