import { describe, expect, it } from "vitest"
import type { ChartTheme } from "./figure-spec"
import { AMOUNT_SIZE, applyHouseStyle, CHART_FONT, EMPHASIS, FONT_SIZE, HALO, HOUSE_DEFAULTS, MARK, OUTLINE, SEAM } from "./house-style"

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
}

type Obj = Record<string, unknown>

describe("applyHouseStyle", () => {
  it("sets the font and ink on the option and keeps HOUSE_DEFAULTS in step", () => {
    const option: Obj = { series: [] }
    applyHouseStyle(option, theme)
    expect(option.textStyle).toEqual({ fontFamily: CHART_FONT, fontSize: FONT_SIZE, color: theme.ink })
    expect(HOUSE_DEFAULTS.textStyle).toEqual({ fontFamily: CHART_FONT, fontSize: FONT_SIZE })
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

  it("outlines bars in ink, thinner inside a stack, and never touches their fill", () => {
    const option: Obj = {
      series: [
        { type: "bar", name: "a", itemStyle: { color: "#123456" } },
        { type: "bar", name: "b", stack: "total", itemStyle: { color: "#654321" } },
      ],
    }
    applyHouseStyle(option, theme)
    const [plain, stacked] = option.series as Obj[]
    expect(plain.itemStyle).toEqual({ color: "#123456", borderColor: theme.ink, borderWidth: MARK, borderRadius: 0 })
    expect(stacked.itemStyle).toEqual({ color: "#654321", borderColor: theme.ink, borderWidth: SEAM, borderRadius: 0 })
  })

  it("styles a sankey's nodes, links and labels and keeps the compiler's label layout", () => {
    const option: Obj = {
      tooltip: { trigger: "item", formatter: "{b}" },
      series: [{ type: "sankey", data: [{ name: "AC", itemStyle: { color: "#abcdef" } }], links: [], label: { overflow: "truncate", width: 120 } }],
    }
    applyHouseStyle(option, theme)
    const [sankey] = option.series as Obj[]
    expect(sankey).toMatchObject({ nodeWidth: 12, nodeGap: 12 })
    expect(sankey.itemStyle).toEqual({ borderColor: theme.ink, borderWidth: MARK, borderRadius: 2 })
    expect(sankey.lineStyle).toEqual({ opacity: 0.55, curveness: 0.5 })
    expect(sankey.labelLayout).toEqual({ hideOverlap: true })
    expect(sankey.returnStyle).toEqual({ ink: theme.ink, surface: theme.surface, fontFamily: CHART_FONT, fontSize: FONT_SIZE })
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
})
