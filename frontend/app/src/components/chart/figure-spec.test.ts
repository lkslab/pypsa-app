import { describe, expect, it, vi } from "vitest"
import type { ECharts } from "echarts"
import { bindFigure, breakAtHyphens, wrapLabel, figureColorings, LABELS_AT_REST, pieceFor, probeTooltip, stepLabel, type FigureSpec, type FigureStyle, fitBandKeys, fitGraphHeight, fitMapHeight, GRAPH_LAYOUT_WIDTH, GRAPH_MAX_HEIGHT, MAP_MAX_HEIGHT } from "./figure-spec"
import { formatQuantity } from "./format"
import { hoverStateFor } from "./hover-row"
import { AMOUNT_SIZE, CREDIT_SIZE, FONT_SIZE, textWidth } from "./house-style"

const plain: FigureStyle = { colorFor: () => undefined, nameFor: (name) => name }
const styled = (color: string | undefined, name?: string): FigureStyle => ({
  colorFor: (n) => (name === undefined || n === name ? color : undefined),
  nameFor: (n) => n,
})

const spec = (overrides: Partial<FigureSpec> = {}): FigureSpec => ({
  version: 1,
  option: {
    dataset: [{ id: "ldc" }],
    series: [{ type: "line", name: "solar", datasetId: "ldc" }],
  },
  datasets: {
    ldc: { columns: ["hour", "load"], rows: [[1, 98.2], [2, 97.9]] },
  },
  ...overrides,
})

describe("bindFigure", () => {
  const theme = {
    categorical: ["#111111"],
    sequential: ["#000000", "#ffffff"],
    diverging: ["#000000", "#ffffff"],
    ink: "#123456",
    muted: "#888888",
    grid: "#dddddd",
    axis: "#cccccc",
    land: "#eeeeee",
    landBorder: "#bbbbbb",
    surface: "#fafafa",
    steel: "#9a9a9a",
    steelLight: "#c9c9c9",
    pale: "#e8e8e8",
    accents: ["#111111"],
    sectors: { Power: "#2563a6", Hydrogen: "#1f9a7a", Other: "#c9c9c9" },
  }

  it("inks a treemap group header with the theme ink, not the fill's", () => {
    const input = spec({
      option: {
        series: [
          {
            type: "treemap",
            upperLabel: { show: true },
            data: [{ name: "AC", colorKey: { dimension: "carrier", value: "AC" }, children: [{ name: "x", value: 1 }] }],
          },
        ],
      },
      datasets: {},
    })
    const out = bindFigure(input, { ...styled("#102030"), theme }).option as {
      series: Array<{ upperLabel: { color: string }; data: Array<{ upperLabel?: unknown }> }>
    }
    expect(out.series[0].upperLabel.color).toBe("#123456")
    expect(out.series[0].data[0].upperLabel).toBeUndefined()
  })

  it("grounds a treemap's level bands and gaps on the theme surface", () => {
    const input = spec({
      option: {
        series: [{ type: "treemap", levels: [{ itemStyle: { gapWidth: 3 } }, { itemStyle: { borderColor: "#123" } }], data: [] }],
      },
      datasets: {},
    })
    const out = bindFigure(input, { ...plain, theme }).option as {
      series: Array<{ itemStyle: Record<string, unknown>; levels: Array<{ itemStyle: Record<string, unknown> }> }>
    }
    expect(out.series[0].itemStyle).toMatchObject({ color: "#fafafa", borderColor: "#fafafa" })
    expect(out.series[0].levels[0].itemStyle).toEqual({ gapWidth: 3, color: "#fafafa", borderColor: "#fafafa" })
    expect(out.series[0].levels[1].itemStyle.borderColor).toBe("#123")
  })

  it("formats a visualMap's end labels with separators and the spec's unit", () => {
    const input = spec({
      option: { visualMap: { type: "continuous", min: 0, max: 32547.6, unit: "MW" }, series: [] },
      datasets: {},
    })
    const map = bindFigure(input, plain).option.visualMap as { formatter: (v: number) => string; unit?: string }
    expect(map.unit).toBeUndefined()
    expect(map.formatter(32547.6)).toBe("32,547.6 MW")
  })

  it("fills a dataset entry that has an id and no source", () => {
    const out = bindFigure(spec(), plain).option
    expect(out.dataset).toEqual([
      { id: "ldc", source: [["hour", "load"], [1, 98.2], [2, 97.9]] },
    ])
  })

  it("leaves an inline source alone", () => {
    const inline = spec({
      option: {
        dataset: [{ id: "ldc", source: [["x"], [1]] }],
        series: [],
      },
    })
    const out = bindFigure(inline, plain).option
    expect(out.dataset).toEqual([{ id: "ldc", source: [["x"], [1]] }])
  })

  it("handles a single-object dataset (not wrapped in an array)", () => {
    const single = spec({
      option: {
        dataset: { id: "ldc" },
        series: [],
      },
    })
    const out = bindFigure(single, plain).option
    expect(out.dataset).toEqual({ id: "ldc", source: [["hour", "load"], [1, 98.2], [2, 97.9]] })
  })

  it("throws on an unknown dataset id", () => {
    const bad = spec({ option: { dataset: [{ id: "missing" }], series: [] } })
    expect(() => bindFigure(bad, plain)).toThrow(/missing/)
  })

  it("applies the carrier colour to a series with no colour of its own", () => {
    const out = bindFigure(spec(), styled("#f5a623", "solar")).option
    const series = (out.series as Array<{ name: string; itemStyle?: { color?: string } }>)[0]
    expect(series.itemStyle?.color).toBe("#f5a623")
  })

  it("does not override a series' own itemStyle.color", () => {
    const owned = spec({
      option: {
        dataset: [{ id: "ldc" }],
        series: [{ type: "line", name: "solar", itemStyle: { color: "#000000" } }],
      },
    })
    const out = bindFigure(owned, styled("#f5a623")).option
    const series = (out.series as Array<{ itemStyle?: { color?: string } }>)[0]
    expect(series.itemStyle?.color).toBe("#000000")
  })

  it("does not override a series' own top-level color", () => {
    const owned = spec({
      option: {
        dataset: [{ id: "ldc" }],
        series: [{ type: "line", name: "solar", color: "#000000" }],
      },
    })
    const out = bindFigure(owned, styled("#f5a623")).option
    const series = (out.series as Array<{ color?: string }>)[0]
    expect(series.color).toBe("#000000")
  })

  it("does not override a series' own lineStyle.color", () => {
    const owned = spec({
      option: {
        dataset: [{ id: "ldc" }],
        series: [{ type: "line", name: "solar", lineStyle: { color: "#000000" } }],
      },
    })
    const out = bindFigure(owned, styled("#f5a623")).option
    const series = (out.series as Array<{ itemStyle?: { color?: string } }>)[0]
    expect(series.itemStyle).toBeUndefined()
  })

  it("does not override a series' own areaStyle.color", () => {
    const owned = spec({
      option: {
        dataset: [{ id: "ldc" }],
        series: [{ type: "line", name: "solar", areaStyle: { color: "#000000" } }],
      },
    })
    const out = bindFigure(owned, styled("#f5a623")).option
    const series = (out.series as Array<{ itemStyle?: { color?: string } }>)[0]
    expect(series.itemStyle).toBeUndefined()
  })

  it("handles a single-object series (not wrapped in an array)", () => {
    const single = spec({
      option: {
        dataset: [{ id: "ldc" }],
        series: { type: "line", name: "solar" },
      },
    })
    const out = bindFigure(single, styled("#f5a623", "solar")).option
    const series = out.series as { itemStyle?: { color?: string } }
    expect(series.itemStyle?.color).toBe("#f5a623")
  })

  it("skips a series whose name colorFor does not resolve", () => {
    const out = bindFigure(spec(), plain).option
    const series = (out.series as Array<{ itemStyle?: { color?: string } }>)[0]
    expect(series.itemStyle).toBeUndefined()
  })

  it("does not mutate the input spec", () => {
    const input = spec()
    const before = JSON.parse(JSON.stringify(input.option))
    bindFigure(input, styled("#f5a623", "solar"))
    expect(input.option).toEqual(before)
  })

  it("aliases rather than deep-clones a dataset's columns/rows into the bound source", () => {
    // Deliberate: bindFigure structuredClones `option`, but reuses the
    // *dataset's* columns/rows arrays by reference (skipping a copy of what
    // can be the bulk of a figure's payload) since nothing here mutates a row
    // or column in place.
    const input = spec()
    const out = bindFigure(input, plain).option
    const source = (out.dataset as Array<{ source?: unknown[] }>)[0]?.source
    expect(source?.[0]).toBe(input.datasets!.ldc.columns)
    expect(source?.[1]).toBe(input.datasets!.ldc.rows[0])
    expect(source?.[2]).toBe(input.datasets!.ldc.rows[1])
  })
})

describe("probeTooltip", () => {
  const chart = (dispatchAction: ECharts["dispatchAction"]) => ({ dispatchAction }) as unknown as ECharts

  it("returns null on a healthy chart", () => {
    expect(probeTooltip(chart(vi.fn()))).toBeNull()
  })

  it("hides the tooltip again after a successful probe", () => {
    const dispatchAction = vi.fn()
    probeTooltip(chart(dispatchAction))
    expect(dispatchAction).toHaveBeenNthCalledWith(1, {
      type: "showTip",
      seriesIndex: 0,
      dataIndex: 0,
    })
    expect(dispatchAction).toHaveBeenNthCalledWith(2, { type: "hideTip" })
  })

  it("returns the error message when dispatchAction throws", () => {
    const boom = vi.fn(() => {
      throw new Error("no series at index 0")
    })
    expect(probeTooltip(chart(boom))).toBe("no series at index 0")
  })
})

describe("bindFigure display names, item colours and maps", () => {
  const style: FigureStyle = {
    colorFor: (n) => ({ onwind: "#235ebc", solar: "#f9d002" })[n],
    nameFor: (n) => ({ onwind: "Onshore Wind", solar: "Solar" })[n] ?? n,
  }

  it("breaks a hyphenated word at the hyphen when it would not fit the label width", () => {
    expect(breakAtHyphens("Combined-Cycle Gas", 66, 11)).toBe("Combined-\nCycle Gas")
    expect(breakAtHyphens("Combined-Cycle Gas", 200, 11)).toBe("Combined-Cycle Gas")
    expect(breakAtHyphens("Open-Cycle Gas", 66, 11)).toBe("Open-Cycle Gas")
    expect(breakAtHyphens("Biomass-to-liquid", 78, 11)).toBe("Biomass-to-\nliquid")
    expect(breakAtHyphens("Combined-Cycle Gas", undefined, 11)).toBe("Combined-Cycle Gas")
    const input: FigureSpec = {
      version: 1,
      option: {
        xAxis: { type: "category", data: ["CCGT"], axisLabel: { width: 60, fontSize: 11 } },
        yAxis: { type: "value" },
        series: [{ type: "bar", data: [1] }],
      },
      datasets: {},
    }
    const named: FigureStyle = { colorFor: () => undefined, nameFor: () => "Combined-Cycle Gas" }
    const out = bindFigure(input, named).option as { xAxis: { axisLabel: { formatter: (v: unknown) => string } } }
    expect(out.xAxis.axisLabel.formatter("CCGT")).toBe("Combined-\nCycle Gas")
  })

  it("shows a category's related ids under its label and in the hover, and an item's detail line", () => {
    const named: FigureStyle = {
      colorFor: () => undefined,
      nameFor: (n) => ({ gas: "Gas", CCGT: "Combined-Cycle Gas", "gas boiler": "Gas boiler" })[n] ?? n,
    }
    const input: FigureSpec = {
      version: 1,
      option: {
        xAxis: { type: "category", data: [{ value: "gas", note: ["CCGT", "gas boiler"] }, "coal"] },
        yAxis: { type: "value", name: "EUR/MWh" },
        tooltip: { trigger: "axis" },
        series: [{ type: "bar", name: "2030", data: [{ name: "gas", value: 28.4, detail: "IEA WEO" }, 9] }],
      },
      datasets: {},
    }
    const out = bindFigure(input, named).option as {
      xAxis: { axisLabel: { formatter: (v: unknown) => string } }
      tooltip: { formatter: (p: unknown) => string }
    }
    expect(out.xAxis.axisLabel.formatter("gas")).toBe("Gas\n(Combined-Cycle Gas, Gas boiler)")
    expect(out.xAxis.axisLabel.formatter("coal")).toBe("coal")
    const html = out.tooltip.formatter([
      {
        axisType: "xAxis.category",
        axisValueLabel: "gas",
        seriesName: "2030",
        seriesType: "bar",
        name: "gas",
        value: 28.4,
        data: { name: "gas", value: 28.4, detail: "IEA WEO" },
        marker: "",
      },
    ])
    expect(html).toContain("Gas <span")
    expect(html).toContain("for Combined-Cycle Gas, Gas boiler")
    expect(html).toContain("<b>28.4</b> EUR/MWh")
    expect(html).toContain(">IEA WEO</span>")
  })

  it("shows a tick's own unit under its label and in the hover, per axis", () => {
    const input: FigureSpec = {
      version: 1,
      option: {
        grid: [{}, {}],
        xAxis: [
          { type: "category", gridIndex: 0, data: [{ value: "battery storage", unit: "EUR/kW power" }, "solar"] },
          { type: "category", gridIndex: 1, data: [{ value: "battery storage", unit: "round trip" }, "nuclear"] },
        ],
        yAxis: [
          { type: "value", gridIndex: 0, name: "EUR/kW" },
          { type: "value", gridIndex: 1, name: "per unit" },
        ],
        tooltip: { trigger: "axis" },
        series: [
          { type: "bar", name: "2030", xAxisIndex: 0, yAxisIndex: 0, data: [214, 683] },
          { type: "scatter", name: "battery storage", xAxisIndex: 1, yAxisIndex: 1, data: [{ name: "round_trip", value: ["battery storage", 0.92] }] },
        ],
      },
      datasets: {},
    }
    const out = bindFigure(input, plain).option as {
      xAxis: { axisLabel: { formatter: (v: unknown) => string } }[]
      tooltip: { formatter: (p: unknown) => string }
    }
    expect(out.xAxis[0].axisLabel.formatter("battery storage")).toBe("battery storage\n[EUR/kW power]")
    expect(out.xAxis[0].axisLabel.formatter("solar")).toBe("solar")
    expect(out.xAxis[1].axisLabel.formatter("battery storage")).toBe("battery storage\n[round trip]")
    const hover = (seriesIndex: number, axisValueLabel: string, value: unknown) =>
      out.tooltip.formatter([{ axisType: "xAxis.category", axisValueLabel, seriesIndex, seriesName: "2030", seriesType: "bar", value, marker: "" }])
    expect(hover(0, "battery storage", 214)).toContain("<b>214</b> EUR/kW power")
    expect(hover(0, "solar", 683)).toContain("<b>683</b> EUR/kW")
    expect(hover(1, "battery storage", ["battery storage", 0.92])).toContain("<b>0.92</b> round trip")
  })

  it("installs name formatters on the legend, category axes and labels without renaming anything", () => {
    const input = spec({
      option: {
        legend: { data: ["onwind", "solar"] },
        xAxis: { type: "category", data: ["onwind", "solar"] },
        yAxis: { type: "value", name: "GW" },
        tooltip: { trigger: "axis" },
        series: [{ type: "bar", name: "onwind", data: [1, 2] }],
      },
      datasets: {},
    })
    const out = bindFigure(input, style).option as Record<string, unknown>
    const legend = out.legend as { data: string[]; formatter: (n: string) => string; type: string }
    expect(legend.data).toEqual(["onwind", "solar"])
    expect(legend.formatter("onwind")).toBe("Onshore Wind")
    expect(legend.type).toBe("plain")
    const axis = out.xAxis as { data: string[]; axisLabel: { formatter: (v: unknown) => string } }
    expect(axis.data).toEqual(["onwind", "solar"])
    expect(axis.axisLabel.formatter("solar")).toBe("Solar")
    const tooltip = out.tooltip as { formatter: (p: unknown) => string }
    const html = tooltip.formatter([
      { seriesName: "onwind", name: "solar", value: 12.345, marker: "", axisValueLabel: "solar", axisType: "category" },
    ])
    expect(html).toContain("Solar")
    expect(html).toContain("Onshore Wind")
    expect(html).toContain("12.3")
    expect(html).toContain("GW")
    // each name once, by its display name: the raw id is the Source view's
    expect(html).not.toContain("onwind")
    expect(html.match(/Onshore Wind/g)).toHaveLength(1)
  })

  it("takes the unit from the series' own value axis and shows only the y of a numeric-x point", () => {
    const input = spec({
      option: {
        xAxis: { type: "value", name: "Share of hours (%)" },
        yAxis: [
          { type: "value", name: "EUR/MWh" },
          { type: "value", name: "GW" },
        ],
        tooltip: { trigger: "axis" },
        series: [
          { type: "line", name: "DE", datasetId: "d", encode: { x: "share", y: "DE" } },
          { type: "line", name: "load", yAxisIndex: 1, datasetId: "d", encode: { x: "share", y: "load" } },
        ],
      },
      datasets: { d: { columns: ["share", "DE", "load"], rows: [[0, 120.5, 60]] } },
    })
    const out = bindFigure(input, style).option as { tooltip: { formatter: (p: unknown) => string } }
    const point = (seriesIndex: number, seriesName: string, dim: number) => ({
      seriesIndex,
      seriesName,
      seriesType: "line",
      value: [0, 120.5, 60],
      encode: { x: [0], y: [dim] },
      axisValueLabel: "0",
      axisType: "xAxis.value",
      marker: "",
    })
    const html = out.tooltip.formatter([point(0, "DE", 1), point(1, "load", 2)])
    // three significant digits, as the chart's own labels letter it
    expect(html).toContain("<b>121</b> EUR/MWh")
    expect(html).toContain("<b>60</b> GW")
    expect(html).not.toContain("Share of hours")
    expect(html).not.toContain("/ 0")
    // An item-triggered point (a scatter) still shows both of its numbers.
    const single = out.tooltip.formatter({ ...point(0, "DE", 1), seriesIndex: undefined })
    expect(single).toContain("121 / 0")
  })

  it("names only the series on an axis-triggered line, since the header carries the axis value", () => {
    const input = spec({
      option: {
        xAxis: { type: "time" },
        yAxis: { type: "value", name: "EUR/MWh" },
        tooltip: { trigger: "axis" },
        series: [
          { type: "line", name: "upper", datasetId: "d", encode: { x: "t", y: "upper" } },
          { type: "line", name: "lower", datasetId: "d", encode: { x: "t", y: "lower" } },
        ],
      },
      datasets: { d: { columns: ["t", "upper", "lower"], rows: [["2025-04-21T21:00:00", -0.02, -0.01]] } },
    })
    const out = bindFigure(input, plain).option as { tooltip: { formatter: (p: unknown) => string } }
    const point = (seriesIndex: number, seriesName: string, dim: number) => ({
      seriesIndex,
      seriesName,
      seriesType: "line",
      value: ["2025-04-21T21:00:00", -0.02, -0.01],
      encode: { x: [0], y: [dim] },
      axisValueLabel: "2025-04-21 21:00:00",
      axisType: "xAxis.time",
      marker: "",
    })
    expect(out.tooltip.formatter([point(0, "upper", 1), point(1, "lower", 2)])).toBe(
      "2025-04-21 21:00:00" +
        `<div data-series="0">upper <b>-0.02</b> EUR/MWh</div>` +
        `<div data-series="1">lower <b>-0.01</b> EUR/MWh</div>`,
    )
    // An item-triggered point has no header, so it keeps the item name.
    expect(out.tooltip.formatter({ ...point(0, "upper", 1), name: "Apr 21" })).toContain("upper · Apr 21")
  })

  it("honours a template tooltip with display names substituted", () => {
    const input = spec({
      option: { tooltip: { trigger: "item", formatter: "{b}: {c} TWh ({d}%)" }, series: [] },
      datasets: {},
    })
    const out = bindFigure(input, style).option as { tooltip: { formatter: (p: unknown) => string } }
    const html = out.tooltip.formatter({ name: "onwind", value: 3, percent: 40 })
    // the display name once, then the template's tail with its own unit
    expect(html).toBe("Onshore Wind: 3 TWh (40%)")
  })

  it("colours pie slices, sankey nodes and per-category bars by item name", () => {
    const input = spec({
      option: {
        series: [
          { type: "pie", data: [{ name: "onwind", value: 1 }, { name: "solar", value: 2 }] },
          { type: "sankey", data: [{ name: "onwind" }], links: [] },
          { type: "bar", colorBy: "data", name: "base", data: [{ name: "solar", value: 1 }] },
        ],
      },
      datasets: {},
    })
    const out = bindFigure(input, style).option as { series: Array<{ data: Array<{ itemStyle?: { color?: string } }> }> }
    expect(out.series[0].data.map((d) => d.itemStyle?.color)).toEqual(["#235ebc", "#f9d002"])
    expect(out.series[1].data[0].itemStyle?.color).toBe("#235ebc")
    expect(out.series[2].data[0].itemStyle?.color).toBe("#f9d002")
  })

  it("colours treemap leaves under a coloured sector header and names both label levels", () => {
    const input = spec({
      option: {
        tooltip: { trigger: "item", formatter: "{b}: {c} bn EUR/a" },
        series: [
          {
            type: "treemap",
            colorBy: "data",
            data: [
              {
                name: "Power",
                itemStyle: { color: "#6b7280" },
                children: [
                  { name: "onwind", value: 3 },
                  { name: "solar", value: 2, itemStyle: { color: "#000000" } },
                ],
              },
              { name: "gas", value: 1 },
            ],
          },
        ],
      },
      datasets: {},
    })
    type Node = { name: string; itemStyle?: { color?: string }; children?: Node[] }
    const out = bindFigure(input, style).option as {
      tooltip: { formatter: (p: unknown) => string }
      series: Array<{
        data: Node[]
        label: { formatter: (p: { name?: string }) => string }
        upperLabel: { formatter: (p: { name?: string }) => string }
      }>
    }
    const [power, gas] = out.series[0].data
    expect(power.itemStyle?.color).toBe("#6b7280")
    expect(power.children?.map((c) => c.itemStyle?.color)).toEqual(["#235ebc", "#000000"])
    expect(gas.itemStyle).toBeUndefined()
    expect(out.series[0].label.formatter({ name: "onwind" })).toBe("Onshore Wind")
    expect(out.series[0].upperLabel.formatter({ name: "Power" })).toBe("Power")
    expect(out.tooltip.formatter({ name: "onwind", value: 3 })).toBe("Onshore Wind: 3 bn EUR/a")
  })

  it("routes a compiler's bare {b} treemap labels and graph node labels through the display name", () => {
    const named: FigureStyle = { ...plain, nameFor: (n) => (n === "wind" ? "Wind" : n) }
    const input = spec({
      option: {
        series: [
          { type: "treemap", label: { formatter: "{b}" }, upperLabel: { formatter: "{b}" }, data: [{ name: "wind", value: 1 }] },
          { type: "graph", label: { show: true }, data: [{ name: "wind" }], links: [] },
        ],
      },
      datasets: {},
    })
    const out = bindFigure(input, named).option as {
      series: Array<{ label: { formatter: (p: { name?: string }) => string }; upperLabel?: { formatter: (p: { name?: string }) => string } }>
    }
    expect(out.series[0].label.formatter({ name: "wind" })).toBe("Wind")
    expect(out.series[0].upperLabel?.formatter({ name: "wind" })).toBe("Wind")
    expect(out.series[1].label.formatter({ name: "wind" })).toBe("Wind")
  })

  it("letters a treemap cell's amount and share, its group's share, and the share in the tooltip", () => {
    const input = spec({
      unit: "EUR",
      option: {
        tooltip: { trigger: "item" },
        series: [
          {
            type: "treemap",
            name: "System cost",
            label: { formatter: "{b}" },
            upperLabel: { formatter: "{b}" },
            data: [{ name: "Power", share: 0.7, children: [{ name: "wind", value: 2.5e9, share: 0.6 }] }],
          },
        ],
      },
      datasets: {},
    })
    const out = bindFigure(input, plain).option as {
      tooltip: { formatter: (p: unknown) => string }
      series: Array<{
        label: { formatter: (p: unknown) => string }
        upperLabel: { formatter: (p: unknown) => string }
      }>
    }
    const leaf = { name: "wind", value: 2.5e9, data: { share: 0.6 } }
    expect(out.series[0].label.formatter(leaf)).toBe("wind\n{amount|2.5 bn EUR · 60 %}")
    expect(out.series[0].upperLabel.formatter({ name: "Power", data: { share: 0.7 } })).toBe("Power  {share|70 %}")
    const tip = out.tooltip.formatter({ ...leaf, seriesName: "System cost", seriesType: "treemap", seriesIndex: 0 })
    // the leaf once, in the same word step as its label; the series name is the panel's title
    expect(tip).toBe("wind <b>2.5 bn</b> EUR (60 %)")
  })

  it("inks a treemap leaf against its dark-adapted fill", () => {
    const input = spec({
      option: { series: [{ type: "treemap", colorBy: "data", data: [{ name: "wind", value: 1 }] }] },
      datasets: {},
    })
    const ink = (fill: string) =>
      (bindFigure(input, styled(fill)).option as { series: Array<{ data: Array<{ label: { color: string } }> }> }).series[0].data[0].label.color
    expect(ink("#96a9da")).toBe("#0b0b0b")
    expect(ink("#1a2a5a")).toBe("#ffffff")
  })

  it("materialises a dataset-driven pie into coloured items", () => {
    const input = spec({
      option: {
        dataset: [{ id: "mix" }],
        series: [{ type: "pie", datasetId: "mix", encode: { itemName: "carrier", value: "twh" } }],
      },
      datasets: { mix: { columns: ["carrier", "twh"], rows: [["onwind", 5], ["solar", 7]] } },
    })
    const out = bindFigure(input, style).option as {
      series: Array<{ datasetId?: string; data: Array<{ name: string; value: unknown; itemStyle?: { color?: string } }> }>
    }
    expect(out.series[0].datasetId).toBeUndefined()
    expect(out.series[0].data).toEqual([
      { name: "onwind", value: 5, itemStyle: { color: "#235ebc" } },
      { name: "solar", value: 7, itemStyle: { color: "#f9d002" } },
    ])
  })

  it("colours a line's stroke and area too", () => {
    const input = spec({
      option: { series: [{ type: "line", name: "onwind", areaStyle: { opacity: 0.8 } }] },
      datasets: {},
    })
    const out = bindFigure(input, style).option as {
      series: Array<{ itemStyle: { color: string }; lineStyle: { color: string }; areaStyle: { color: string; opacity: number } }>
    }
    expect(out.series[0].lineStyle.color).toBe("#235ebc")
    expect(out.series[0].areaStyle).toEqual({ opacity: 0.8, color: "#235ebc" })
  })

  it("renames maps to a content hash and returns them for registration", () => {
    const regions = { type: "FeatureCollection", features: [] }
    const input = spec({
      option: {
        geo: { map: "study" },
        series: [{ type: "map", map: "study", data: [] }],
      },
      datasets: {},
      maps: { study: regions },
      height: 480,
    })
    const out = bindFigure(input, style)
    const [hashed] = Object.keys(out.maps)
    expect(hashed).toMatch(/^map-[0-9a-f]+$/)
    expect(out.maps[hashed]).toBe(regions)
    expect((out.option as { geo: { map: string } }).geo.map).toBe(hashed)
    expect((out.option as { series: Array<{ map: string }> }).series[0].map).toBe(hashed)
    expect(out.height).toBe(480)
    // The same content always gets the same name.
    expect(Object.keys(bindFigure(input, style).maps)).toEqual([hashed])
  })

  it("fills a map series and its legend swatch with its colorKey, and only the border of a hollow one", () => {
    const input = spec({
      option: {
        geo: { map: "land" },
        series: [
          { type: "map", map: "gas", name: "gas field", colorKey: { dimension: "kind", value: "gas field" }, data: [] },
          {
            type: "map",
            map: "skipped",
            name: "not counted",
            colorKey: { dimension: "kind", value: "not counted" },
            itemStyle: { areaColor: "rgba(0,0,0,0)", borderWidth: 0.5 },
            data: [],
          },
        ],
      },
      datasets: {},
      maps: { land: { type: "FeatureCollection", features: [] } },
    })
    const colorFor = (name: string) => ({ "gas field": "#e0577a", "not counted": "#e39aae" })[name]
    const theme = {
      categorical: ["#111111"],
      sequential: ["#000000", "#ffffff"],
      diverging: ["#000000", "#ffffff"],
      ink: "#123456",
      muted: "#888888",
      grid: "#dddddd",
      axis: "#cccccc",
      land: "#eeeeee",
      landBorder: "#bbbbbb",
      surface: "#fafafa",
      steel: "#9a9a9a",
      steelLight: "#c9c9c9",
      pale: "#e8e8e8",
      accents: ["#111111"],
      sectors: { Other: "#c9c9c9" },
    }
    const out = bindFigure(input, { colorFor, nameFor: (n) => n, theme }).option as {
      series: Array<{ itemStyle: Record<string, unknown> }>
    }
    expect(out.series[0].itemStyle).toEqual({ color: "#e0577a", areaColor: "#e0577a", borderColor: "#9d3d55" })
    expect(out.series[1].itemStyle).toEqual({
      areaColor: "rgba(0,0,0,0)",
      borderWidth: 0.5,
      color: "rgba(0,0,0,0)",
      borderColor: "#e39aae",
    })
  })

  it("colours a graph's edges by the bus carrier they name", () => {
    const input = spec({
      option: {
        series: [
          {
            type: "graph",
            name: "conversions",
            itemStyle: { color: "#8c8c8c" },
            data: [{ name: "AC" }, { name: "onwind" }],
            links: [
              { source: "onwind", target: "AC", carrier: "AC" },
              { source: "AC", target: "onwind", carrier: "AC", lineStyle: { color: "#000" } },
              { source: "AC", target: "onwind" },
            ],
          },
        ],
      },
      datasets: {},
    })
    const out = bindFigure(input, styled("#70af1d", "AC")).option as {
      series: { itemStyle: { color: string }; links: { lineStyle?: { color?: string } }[] }[]
    }
    expect(out.series[0].links.map((l) => l.lineStyle?.color)).toEqual(["#70af1d", "#000", undefined])
    // The series' own colour is kept, so the sector fills stay untouched.
    expect(out.series[0].itemStyle.color).toBe("#8c8c8c")
  })

  it("defaults the height and adds a grid only where axes exist without one", () => {
    const withAxes = bindFigure(spec({ option: { xAxis: {}, yAxis: {}, series: [] }, datasets: {} }), plain)
    expect(withAxes.height).toBe(360)
    expect((withAxes.option as { grid: { containLabel: boolean } }).grid.containLabel).toBe(true)
    const pie = bindFigure(spec({ option: { series: [{ type: "pie", data: [] }] }, datasets: {} }), plain)
    expect((pie.option as { grid?: unknown }).grid).toBeUndefined()
  })
})

describe("bindFigure facet titles", () => {
  const theme = {
    categorical: ["#111111"], sequential: ["#000000"], diverging: ["#000000"], ink: "#123456", muted: "#888888",
    grid: "#dddddd", axis: "#cccccc", land: "#eeeeee", landBorder: "#bbbbbb", surface: "#fafafa",
    steel: "#9a9a9a", steelLight: "#c9c9c9", pale: "#e8e8e8", accents: ["#111111"],
    sectors: { Power: "#2563a6", Other: "#c9c9c9" },
  }
  const faceted = (): FigureSpec => ({
    option: {
      title: [
        { text: "n1", labelKey: { dimension: "network", value: "n1" } },
        { text: "n2", labelKey: { dimension: "network", value: "n2" } },
        { text: "plain" },
      ],
      series: [{ type: "bar", name: "gas", data: [1] }],
    },
  })
  const names: Record<string, string> = { n1: "Base case", n2: "Stressed" }

  it.each(["#123456", "#f0f0f0"])("names panels after their network and inks them with %s", (ink) => {
    const style: FigureStyle = {
      colorFor: () => undefined,
      nameFor: (name, dimension) => (dimension === "network" ? (names[name] ?? name) : name),
      theme: { ...theme, ink },
    }
    const out = bindFigure(faceted(), style).option as { title: Array<{ text: string; textStyle?: { color?: string } }> }
    expect(out.title.map((t) => t.text)).toEqual(["Base case", "Stressed", "plain"])
    expect(out.title.map((t) => t.textStyle?.color)).toEqual([ink, ink, ink])
  })

  it("leaves a title without a labelKey untouched", () => {
    const style: FigureStyle = { colorFor: () => undefined, nameFor: () => "X" }
    const out = bindFigure(faceted(), style).option as { title: Array<{ text: string }> }
    expect(out.title[2].text).toBe("plain")
  })
})

describe("bindFigure colorKey and layout", () => {
  const keyed = (dimension: string, value: string) => ({ type: "bar", name: value, colorKey: { dimension, value }, data: [1] })

  it("resolves a colorKey through the style with its dimension", () => {
    const seen: Array<[string, string | undefined]> = []
    const style: FigureStyle = {
      colorFor: (name, dimension) => {
        seen.push([name, dimension])
        return "#abcdef"
      },
      nameFor: (name) => name,
    }
    const out = bindFigure({ option: { series: [keyed("network", "n1")] } }, style).option
    expect(seen).toContainEqual(["n1", "network"])
    expect((out.series as Array<{ itemStyle?: { color?: string } }>)[0].itemStyle?.color).toBe("#abcdef")
  })

  it("colours data items that carry a colorKey and treats their series as per-item", () => {
    const style: FigureStyle = { colorFor: (name) => `c-${name}`, nameFor: (name) => name }
    const option = {
      series: [{ type: "bar", name: "total", data: [{ name: "gas", value: 1, colorKey: { dimension: "carrier", value: "gas" } }] }],
    }
    const out = bindFigure({ option }, style).option
    const item = (out.series as Array<{ data: Array<{ itemStyle?: { color?: string } }>; itemStyle?: unknown }>)[0]
    expect(item.data[0].itemStyle?.color).toBe("c-gas")
    expect(item.itemStyle).toBeUndefined()
  })

  it("adds legend rows, and height, when the chart is narrow", () => {
    const names = Array.from({ length: 30 }, (_, i) => `carrier number ${i}`)
    const option = () => ({
      legend: { bottom: 0, left: 0, data: names },
      series: names.map((name) => ({ type: "bar", name, data: [1] })),
    })
    const wide = bindFigure({ option: option(), height: 360 }, plain, { width: 1200 })
    const narrow = bindFigure({ option: option(), height: 360 }, plain, { width: 320 })
    expect(narrow.legendHeight).toBeGreaterThan(wide.legendHeight)
    expect(narrow.height).toBe(360 + narrow.legendHeight)
  })

  it("renames maps to content hashes", () => {
    const geojson = { type: "FeatureCollection", features: [] }
    const out = bindFigure({ option: { geo: { map: "basemap" }, series: [] }, maps: { basemap: geojson } }, plain)
    const [hashed] = Object.keys(out.maps)
    expect(hashed).toMatch(/^map-/)
    expect((out.option.geo as { map: string }).map).toBe(hashed)
  })

  it("scales a value axis once to the prefix its largest bar needs, and the bar labels with it", () => {
    const theme = {
      categorical: ["#111111"],
      sequential: ["#000000", "#ffffff"],
      diverging: ["#000000", "#ffffff"],
      ink: "#123456",
      muted: "#888888",
      grid: "#dddddd",
      axis: "#cccccc",
      land: "#eeeeee",
      landBorder: "#bbbbbb",
      surface: "#fafafa",
      steel: "#9a9a9a",
      steelLight: "#c9c9c9",
      pale: "#e8e8e8",
      accents: ["#111111"],
      sectors: { Power: "#2563a6", Other: "#c9c9c9" },
    }
    const input: FigureSpec = {
      version: 1,
      option: {
        xAxis: { type: "category", data: ["oil", "dac"] },
        yAxis: { type: "value", name: "t_co2" },
        tooltip: { trigger: "axis" },
        series: [{ type: "bar", name: "total", data: [{ name: "oil", value: 1.06e8 }, { name: "dac", value: -1.25e7 }] }],
      },
      datasets: {},
    }
    const out = bindFigure(input, { ...plain, theme }).option as {
      yAxis: { name: string; axisLabel: { formatter: (v: number) => string } }
      tooltip: { formatter: (p: unknown) => string }
      series: Array<{ label: { show: boolean; formatter: (p: { value: unknown }) => string } }>
    }
    expect(out.yAxis.name).toBe("Mt CO₂")
    expect(out.yAxis.axisLabel.formatter(2e7)).toBe("20")
    expect(out.yAxis.axisLabel.formatter(-1.25e7)).toBe("-12.5")
    expect(out.series[0].label.show).toBe(true)
    expect(out.series[0].label.formatter({ value: 1.06e8 })).toBe("106")
    expect(out.series[0].label.formatter({ value: -1.25e7 })).toBe("-12.5")
    // the tooltip keeps the raw unit, scaled on its own to three significant digits
    const html = out.tooltip.formatter([
      { seriesName: "total", name: "oil", value: 1.0612e8, marker: "", axisValueLabel: "oil", axisType: "xAxis.category", seriesType: "bar" },
    ])
    expect(html).toContain("<b>106</b> Mt CO₂")
  })

  it("keeps a few vertical bars together on a centred grid and leaves full rows alone", () => {
    const chart = (categories: string[]) =>
      ({
        version: 1,
        option: {
          grid: { left: 8, right: 24, top: 36, bottom: 8, containLabel: true },
          xAxis: { type: "category", data: categories },
          yAxis: { type: "value", name: "t_co2" },
          series: [{ type: "bar", name: "total", data: categories.map((_, i) => i + 1) }],
        },
        datasets: {},
      }) satisfies FigureSpec
    const few = bindFigure(chart(["coal", "lignite"]), plain, { width: 900 }).option as { grid: Record<string, unknown> }
    expect(few.grid).toEqual({ left: "center", width: 64 + 2 * 76, top: 36, bottom: 8, containLabel: true })
    const six = bindFigure(chart(["a", "b", "c", "d", "e", "f"]), plain, { width: 500 }).option as { grid: Record<string, unknown> }
    expect(six.grid).toEqual({ left: 8, right: 24, top: 36, bottom: 8, containLabel: true })
    // horizontal bars and faceted grids keep their layout
    const horizontal: FigureSpec = {
      version: 1,
      option: {
        grid: { left: 8, right: 24, top: 24, bottom: 44, containLabel: true },
        xAxis: { type: "value", name: "MWh" },
        yAxis: { type: "category", data: ["a"], inverse: true },
        series: [{ type: "bar", name: "total", data: [1] }],
      },
      datasets: {},
    }
    expect((bindFigure(horizontal, plain, { width: 900 }).option as { grid: { left: unknown } }).grid.left).toBe(8)
  })

  it("narrows a plot to the width it asks for, centred, and fills a card narrower than that", () => {
    const chart = (plotWidth: number) =>
      ({
        version: 1,
        option: {
          grid: { left: 8, right: 24, top: 24, bottom: 44, containLabel: true },
          xAxis: { type: "value", min: 0, max: 100 },
          yAxis: { type: "value", name: "EUR/MWh" },
          series: [{ type: "line", name: "AC", data: [[0, 50], [100, 50]] }],
          plotWidth,
        },
        datasets: {},
      }) satisfies FigureSpec
    const flat = bindFigure(chart(320), plain, { width: 900 }).option as Record<string, unknown>
    expect(flat.grid).toEqual({ left: "center", width: 320, top: 24, bottom: 44, containLabel: true })
    expect(flat.plotWidth).toBeUndefined()
    const phone = bindFigure(chart(320), plain, { width: 340 }).option as Record<string, unknown>
    expect(phone.grid).toEqual({ left: 8, right: 24, top: 24, bottom: 44, containLabel: true })
    expect(phone.plotWidth).toBeUndefined()
  })

  it("cuts a sankey's labels to its column pitch and sizes each node's hover card to its whole name", () => {
    const chart = (links: Array<{ source: string; target: string }>) =>
      ({
        version: 1,
        unit: "MWh",
        option: {
          series: [
            {
              type: "sankey",
              left: 28,
              right: 28,
              data: [{ name: "a", value: 1.5e6 }, { name: "b", value: 1.5e6 }, { name: "c", value: 1.5e6 }],
              links,
              label: { overflow: "truncate", width: 150 },
            },
          ],
        },
        datasets: {},
      }) satisfies FigureSpec
    type Out = { series: Array<{ label: Record<string, unknown>; data: Array<{ emphasis?: unknown }> }> }
    const chain = [{ source: "a", target: "b" }, { source: "b", target: "c" }]
    // three columns over 300 px: a pitch of (300 - 56 - 12) / 2 = 116, less the node and its gap
    const tight = bindFigure(chart(chain), plain, { width: 300 }).option as Out
    expect(tight.series[0].label).toMatchObject({ width: 98, overflow: "truncate" })
    // the card takes the name or the amount row, whichever is wider
    const card = Math.max(textWidth("a", FONT_SIZE), textWidth(formatQuantity(1.5e6, "MWh"), AMOUNT_SIZE))
    expect(tight.series[0].data.map((d) => d.emphasis)).toEqual(Array(3).fill({ label: { width: card } }))
    // room enough keeps the compiler's width; too little keeps it too, a few letters and an ellipsis name nothing
    expect((bindFigure(chart(chain), plain, { width: 900 }).option as Out).series[0].label.width).toBe(150)
    expect((bindFigure(chart(chain), plain, { width: 160 }).option as Out).series[0].label.width).toBe(150)
    // links that loop place no columns and leave the width alone
    const loop = [...chain, { source: "c", target: "a" }]
    expect((bindFigure(chart(loop), plain, { width: 300 }).option as Out).series[0].label.width).toBe(150)
  })

  it("keeps a unit the prefix cannot move and letters its ticks in words", () => {
    const input: FigureSpec = {
      version: 1,
      option: {
        xAxis: { type: "category", data: ["a"] },
        yAxis: { type: "value", name: "EUR/MWh" },
        series: [{ type: "bar", name: "total", data: [2.5e6] }],
      },
      datasets: {},
    }
    const out = bindFigure(input, plain).option as { yAxis: { name: string; axisLabel: { formatter: (v: number) => string } } }
    expect(out.yAxis.name).toBe("EUR/MWh")
    expect(out.yAxis.axisLabel.formatter(2.5e6)).toBe("2.5M")
  })

  it("hides a dense graph's component labels at rest, keeping the hubs', and leaves a small graph alone", () => {
    const graph = (count: number): FigureSpec => ({
      version: 1,
      option: {
        series: [
          {
            type: "graph",
            data: [
              { name: "AC", kind: "bus", colorKey: { dimension: "sector", value: "Power" }, label: { position: "left" } },
              ...Array.from({ length: count }, (_, i) => ({
                name: `g${i}`,
                kind: "generator",
                colorKey: { dimension: "sector", value: "Power" },
              })),
              { name: "​0", kind: "frame", colorKey: { dimension: "sector", value: "Other" }, label: { show: false } },
            ],
            links: [],
            sectors: [],
            label: { show: true, position: "right" },
          },
        ],
      },
      datasets: {},
    })
    type Out = { series: { label: { show?: boolean }; detailLabels?: boolean; data: { label?: { show?: boolean } }[] }[] }
    const dense = (bindFigure(graph(LABELS_AT_REST), plain).option as Out).series[0]
    expect(dense.label.show).toBe(false)
    expect(dense.detailLabels).toBe(true)
    expect(dense.data[0].label).toMatchObject({ position: "left", show: true })
    expect(dense.data[1].label).toBeUndefined()
    const small = (bindFigure(graph(LABELS_AT_REST - 1), plain).option as Out).series[0]
    expect(small.label.show).toBe(true)
    expect(small.detailLabels).toBeUndefined()
  })

  it("scales a stacked axis by the stack's height, not its tallest segment", () => {
    const input: FigureSpec = {
      version: 1,
      option: {
        xAxis: { type: "category", data: ["a"] },
        yAxis: { type: "value", name: "MWh" },
        series: [
          { type: "bar", name: "x", stack: "total", data: [600] },
          { type: "bar", name: "y", stack: "total", data: [600] },
        ],
      },
      datasets: {},
    }
    const out = bindFigure(input, plain).option as { yAxis: { name: string; axisLabel: { formatter: (v: number) => string } } }
    expect(out.yAxis.name).toBe("GWh")
    expect(out.yAxis.axisLabel.formatter(1000)).toBe("1")
  })
})

describe("fitGraphHeight", () => {
  const graph = (preserveAspect: boolean) => ({ series: [{ type: "graph", preserveAspect }] })

  it("grows a proportion-keeping graph's card with a card wider than the layout width", () => {
    expect(fitGraphHeight(graph(true), GRAPH_LAYOUT_WIDTH, 500)).toBe(500)
    expect(fitGraphHeight(graph(true), 2 * GRAPH_LAYOUT_WIDTH - 16, 500)).toBe(16 + 2 * (500 - 16))
    expect(fitGraphHeight(graph(true), 600, 500)).toBe(500)
  })

  it("caps the growth and leaves other figures alone", () => {
    expect(fitGraphHeight(graph(true), 4000, 900)).toBe(GRAPH_MAX_HEIGHT)
    expect(fitGraphHeight(graph(false), 1400, 500)).toBe(500)
    expect(fitGraphHeight({ series: [{ type: "bar" }] }, 1400, 500)).toBe(500)
  })
})

describe("figure colourings", () => {
  const carrier = (value: string, dimension = "carrier") => ({ dimension, value })
  const sector = (value: string) => ({ dimension: "sector", value })
  const flowSpec = (): FigureSpec => ({
    version: 1,
    option: {
      colorings: ["carrier", "sector"],
      coloring: "carrier",
      series: [
        {
          type: "sankey",
          amounts: false,
          data: [
            { name: "wind", value: 1, colorKey: carrier("wind"), nameKey: carrier("wind"), colorKeys: { carrier: carrier("wind"), sector: sector("Power") } },
            { name: "AC load", value: 1, colorKey: carrier("AC"), nameKey: carrier("AC"), colorKeys: { carrier: carrier("AC"), sector: sector("Power") } },
            { name: "AC", value: 2, colorKey: carrier("AC", "bus_carrier"), nameKey: carrier("AC", "bus_carrier"), colorKeys: { carrier: carrier("AC", "bus_carrier"), sector: sector("Power") } },
          ],
          links: [
            { source: "wind", target: "AC", value: 1, colorKey: carrier("wind"), colorKeys: { carrier: carrier("wind"), sector: sector("Power") } },
            { source: "AC", target: "AC load", value: 1, colorKey: carrier("AC"), colorKeys: { carrier: carrier("AC"), sector: sector("Power") } },
          ],
        },
      ],
    },
  })
  const colours: Record<string, string> = { wind: "#0000aa", AC: "#00aa00", Power: "#aa0000" }
  const style: FigureStyle = {
    colorFor: (name) => colours[name],
    nameFor: (name, dimension) => (dimension === "carrier" || dimension === "bus_carrier" ? name.toUpperCase() : name),
  }
  type Bound = {
    series: Array<{
      data: Array<{ name: string; itemStyle?: { color?: string } }>
      links: Array<{ lineStyle?: { color?: string } }>
      label: { formatter: (p: { name?: string; value?: unknown }) => string }
    }>
  }

  it("reads the colourings and the one an option opens in", () => {
    expect(figureColorings(flowSpec().option)).toEqual({ options: ["carrier", "sector"], initial: "carrier" })
    expect(figureColorings({ colorings: ["carrier"] })).toBeUndefined()
    expect(figureColorings({ series: [] })).toBeUndefined()
  })

  it("recolours every node and flow by the chosen colouring and keeps their carrier names", () => {
    const byCarrier = bindFigure(flowSpec(), style).option as unknown as Bound
    expect(byCarrier.series[0].data.map((d) => d.itemStyle?.color)).toEqual(["#0000aa", "#00aa00", "#00aa00"])
    const bySector = bindFigure(flowSpec(), style, { coloring: "sector" }).option as unknown as Bound
    const [series] = bySector.series
    expect(series.data.map((d) => d.itemStyle?.color)).toEqual(["#aa0000", "#aa0000", "#aa0000"])
    expect(series.links.map((l) => l.lineStyle?.color)).toEqual(["#aa0000", "#aa0000"])
    // named by the carrier, the suffix kept, and no amount row on a uniform sankey
    expect(series.label.formatter({ name: "wind", value: 1 })).toBe("WIND")
    expect(series.label.formatter({ name: "AC load", value: 1 })).toBe("AC load")
    expect(series.label.formatter({ name: "AC", value: 2 })).toBe("AC")
  })

  it("ignores a colouring the option does not offer", () => {
    const bound = bindFigure(flowSpec(), style, { coloring: "network" }).option as unknown as Bound
    expect(bound.series[0].data[0].itemStyle?.color).toBe("#0000aa")
  })
})

describe("mark lines and lonely legends", () => {
  const theme = {
    categorical: ["#111111"],
    sequential: ["#000000", "#ffffff"],
    diverging: ["#000000", "#ffffff"],
    ink: "#123456",
    muted: "#888888",
    grid: "#dddddd",
    axis: "#cccccc",
    land: "#eeeeee",
    landBorder: "#bbbbbb",
    surface: "#fafafa",
    steel: "#9a9a9a",
    steelLight: "#c9c9c9",
    pale: "#e8e8e8",
    accents: ["#111111"],
    sectors: { Power: "#2563a6", Other: "#c9c9c9" },
  }
  type Mark = { name?: string; label: { formatter: () => string } }

  it("labels a mark line with its name and its level in the axis' raw unit, keeping an own formatter", () => {
    const input = spec({
      option: {
        xAxis: { type: "time" },
        yAxis: { type: "value", name: "MW" },
        series: [
          {
            type: "line",
            name: "battery",
            data: [["2013-01-01", 1200]],
            markLine: {
              data: [
                { yAxis: 1500, name: "capacity" },
                { yAxis: 100, name: "≥ 100: 12 % of snapshots", label: { formatter: "{b}" } },
                { yAxis: 0 },
              ],
            },
          },
        ],
      },
      datasets: {},
    })
    const out = bindFigure(input, { ...styled("#102030"), theme }).option as {
      series: Array<{ markLine: { symbol: string; silent: boolean; lineStyle: { width: number }; label: { color: string }; data: Mark[] } }>
    }
    const marks = out.series[0].markLine
    expect(marks.data[0].label.formatter()).toBe("capacity 1.5 GW")
    expect(marks.data[1].label.formatter).toBe("{b}")
    expect(marks.data[2].label).toBeUndefined()
    // the house style: no symbols, inert, thin, a muted small label
    expect(marks.symbol).toBe("none")
    expect(marks.silent).toBe(true)
    expect(marks.lineStyle.width).toBeCloseTo(1.15)
    expect(marks.label.color).toBe("#888888")
  })

  it("colours a band series through its translucent area and keeps the opacity", () => {
    const input = spec({
      option: {
        series: [{ type: "line", name: "battery", data: [1], lineStyle: { width: 0 }, areaStyle: { opacity: 0.25 }, colorKey: { dimension: "carrier", value: "battery" } }],
      },
      datasets: {},
    })
    const out = bindFigure(input, { ...styled("#102030", "battery"), theme }).option as {
      series: Array<{ areaStyle: { opacity: number; color: string } }>
    }
    expect(out.series[0].areaStyle).toEqual({ opacity: 0.25, color: "#102030" })
  })

  it("drops a legend with one name and keeps one with two", () => {
    const lonely = spec({
      option: { legend: { bottom: 0, data: ["solar"] }, xAxis: { type: "time" }, yAxis: { type: "value" }, series: [{ type: "line", name: "solar", data: [1] }] },
      datasets: {},
    })
    const alone = bindFigure(lonely, plain)
    expect((alone.option as { legend?: unknown }).legend).toBeUndefined()
    expect(alone.legendHeight).toBe(0)
    const pair = spec({
      option: {
        legend: { bottom: 0 },
        xAxis: { type: "time" },
        yAxis: { type: "value" },
        series: [
          { type: "line", name: "solar", data: [1] },
          { type: "line", name: "wind", data: [2] },
        ],
      },
      datasets: {},
    })
    const both = bindFigure(pair, plain)
    expect((both.option as { legend?: { bottom: number } }).legend?.bottom).toBe(0)
    expect(both.legendHeight).toBeGreaterThan(0)
  })

  it("scales each panel's value axis on its own under one slider over both time axes", () => {
    const input = spec({
      option: {
        grid: [{ top: 20, height: 100 }, { top: 160, height: 100 }],
        xAxis: [{ type: "time", gridIndex: 0 }, { type: "time", gridIndex: 1 }],
        yAxis: [{ type: "value", name: "MW", gridIndex: 0 }, { type: "value", name: "MWh", gridIndex: 1 }],
        dataZoom: [{ type: "slider", xAxisIndex: [0, 1], bottom: 4, height: 24 }, { type: "inside", xAxisIndex: [0, 1] }],
        series: [
          { type: "line", name: "battery", data: [["2013-01-01", 2000]], xAxisIndex: 0, yAxisIndex: 0 },
          { type: "line", name: "battery", data: [["2013-01-01", 8000]], xAxisIndex: 1, yAxisIndex: 1 },
        ],
      },
      datasets: {},
    })
    const out = bindFigure(input, { ...styled("#102030"), theme }).option as {
      yAxis: Array<{ name: string }>
      dataZoom: Array<{ xAxisIndex: number[]; fillerColor?: string; type: string }>
    }
    expect(out.yAxis.map((a) => a.name)).toEqual(["GW", "GWh"])
    expect(out.dataZoom[0].xAxisIndex).toEqual([0, 1])
    expect(out.dataZoom[0].fillerColor).toBeDefined()
    expect(out.dataZoom[1].fillerColor).toBeUndefined()
  })
})

describe("bindFigure map context", () => {
  const theme = {
    categorical: ["#111111"],
    sequential: ["#000000", "#ffffff"],
    diverging: ["#000000", "#ffffff"],
    ink: "#123456",
    muted: "#888888",
    grid: "#dddddd",
    axis: "#cccccc",
    land: "#eeeeee",
    landBorder: "#bbbbbb",
    surface: "#fafafa",
    steel: "#9a9a9a",
    steelLight: "#c9c9c9",
    pale: "#e8e8e8",
    accents: ["#111111"],
    sectors: { Other: "#c9c9c9" },
    map: {
      land: "#f7f5ee",
      water: "#d3e2ec",
      forest: "#cbdbc2",
      builtUp: "#cecbc5",
      river: "#9fc2d9",
      motorway: "#a08f7c",
      trunk: "#b9ada0",
      rail: "#a39d94",
      coast: "#6b665f",
      stateBorder: "#7a7a7a",
      countryBorder: "#3d3d3d",
      place: "#0b1f45",
    },
  }
  const input = () =>
    spec({
      option: {
        geo: [{ map: "land", mapRole: "land", itemStyle: { borderWidth: 0 } }],
        series: [
          { type: "map", map: "osm:water", name: "water", mapRole: "water", itemStyle: { borderWidth: 0 }, data: [] },
          { type: "lines", name: "motorwayCasing", mapRole: "motorwayCasing", lineStyle: { width: 2.4, opacity: 0.8 }, data: [] },
          { type: "lines", name: "motorway", mapRole: "motorway", lineStyle: { width: 1.1, opacity: 1 }, data: [] },
          { type: "map", map: "gas", name: "gas field", colorKey: { dimension: "kind", value: "gas field" }, data: [] },
          { type: "scatter", name: "place", mapRole: "place", label: { show: true }, itemStyle: { borderWidth: 1 }, data: [] },
        ],
      },
      datasets: {},
      maps: { land: { type: "FeatureCollection", features: [] }, "osm:water": { type: "FeatureCollection", features: [] }, gas: { type: "FeatureCollection", features: [] } },
    })
  const colorFor = (name: string) => ({ "gas field": "#e0577a" })[name] ?? "#ff00ff"

  it("colours every context series by its role from the map tokens, never the palette", () => {
    const out = bindFigure(input(), { colorFor, nameFor: (n) => n, theme }).option as {
      geo: Array<{ itemStyle: Record<string, unknown> }>
      series: Array<{ itemStyle?: Record<string, unknown>; lineStyle?: Record<string, unknown>; label?: Record<string, unknown> }>
    }
    expect(out.geo[0].itemStyle).toEqual({ borderWidth: 0, areaColor: "#f7f5ee", borderColor: "#f7f5ee" })
    expect(out.series[0].itemStyle).toEqual({ borderWidth: 0, color: "#d3e2ec", areaColor: "#d3e2ec", borderColor: "#d3e2ec" })
    expect(out.series[1].lineStyle).toEqual({ width: 2.4, opacity: 0.8, color: "#fafafa" })
    expect(out.series[2].lineStyle).toEqual({ width: 1.1, opacity: 1, color: "#a08f7c" })
    expect(out.series[3].itemStyle).toEqual({ color: "#e0577a", areaColor: "#e0577a", borderColor: "#9d3d55" })
    expect(out.series[4].itemStyle).toEqual({ borderWidth: 1, color: "#0b1f45", borderColor: "#fafafa" })
    expect(out.series[4].label).toEqual({ show: true, color: "#123456", textBorderColor: "#fafafa" })
  })

  it("letters a map's credit line small and muted, haloed, and wraps it on a narrow card", () => {
    const text = "OpenFreeMap © OpenMapTiles © OpenStreetMap contributors · forests © Copernicus Global Land Service, CC BY 4.0"
    const credited = () =>
      spec({
        option: {
          geo: [{ map: "land", mapRole: "land" }],
          series: [],
          graphic: [{ type: "text", id: "credit", role: "credit", right: 12, bottom: 12, style: { text } }],
        },
        datasets: {},
        maps: { land: { type: "FeatureCollection", features: [] } },
      })
    type Credit = { graphic: Array<{ style: Record<string, unknown> }> }
    const wide = bindFigure(credited(), { colorFor, nameFor: (n) => n, theme }, { width: 900 }).option as Credit
    expect(wide.graphic[0].style).toMatchObject({ text, fill: "#888888", stroke: "#fafafa", fontSize: CREDIT_SIZE, fontWeight: 400 })
    expect(wide.graphic[0].style.width).toBeUndefined()
    const phone = bindFigure(credited(), { colorFor, nameFor: (n) => n, theme }, { width: 340 }).option as Credit
    expect(phone.graphic[0].style).toMatchObject({ width: 340 - 24, overflow: "break" })
  })

  it("inks a map's size key in the support greys on a box of the card ground", () => {
    const keyed = spec({
      option: {
        geo: [{ map: "land", mapRole: "land" }],
        series: [],
        graphic: [
          {
            type: "group",
            role: "sizeKey",
            left: 12,
            bottom: 12,
            children: [
              { type: "rect", role: "sizeKeyGround", shape: { x: 0, y: 0, width: 80, height: 40 } },
              { type: "text", role: "sizeKeyTitle", style: { text: "CO2 per site" } },
              { type: "circle", role: "sizeKeyRing", shape: { cx: 10, cy: 20, r: 6 } },
              { type: "text", role: "sizeKeyText", style: { text: "5 Mt", align: "center" } },
            ],
          },
        ],
      },
      datasets: {},
      maps: { land: { type: "FeatureCollection", features: [] } },
    })
    type Keyed = { graphic: Array<{ children: Array<{ style: Record<string, unknown> }> }> }
    const [ground, title, ring, label] = (bindFigure(keyed, { colorFor, nameFor: (n) => n, theme }, { width: 900 }).option as Keyed).graphic[0].children
    expect(ground.style).toMatchObject({ fill: "#fafafa" })
    expect(title.style).toMatchObject({ text: "CO2 per site", fill: theme.ink, fontWeight: 500 })
    // hollow, so the key claims no sector's hue
    expect(ring.style).toMatchObject({ fill: "none", stroke: "#888888", lineWidth: 1 })
    expect(label.style).toMatchObject({ text: "5 Mt", align: "center", fill: "#888888", fontSize: AMOUNT_SIZE })
  })

  it("rings a network map's pies in the card ground, colours their slices, and keeps a bare ground clear", () => {
    const network = spec({
      option: {
        geo: [{ map: "outline", silent: true, itemStyle: { areaColor: "rgba(0,0,0,0)", borderWidth: 0 } }],
        series: [
          {
            type: "pie",
            name: "DE0",
            coordinateSystem: "geo",
            center: [10, 50],
            radius: 12,
            itemStyle: { borderWidth: 0.6 },
            data: [{ name: "gas field", value: 3, colorKey: { dimension: "carrier", value: "gas field" } }],
          },
        ],
      },
      datasets: {},
      maps: { outline: { type: "FeatureCollection", features: [] } },
    })
    const out = bindFigure(network, { colorFor, nameFor: (n) => n, theme }).option as {
      geo: Array<{ itemStyle: Record<string, unknown> }>
      series: Array<{ itemStyle: Record<string, unknown>; data: Array<{ itemStyle?: Record<string, unknown> }> }>
    }
    expect(out.series[0].itemStyle).toEqual({ borderWidth: 0.6, borderColor: "#fafafa" })
    expect(out.series[0].data[0].itemStyle?.color).toBe("#e0577a")
    expect(out.geo[0].itemStyle.areaColor).toBe("rgba(0,0,0,0)")
  })

  it("edges a shaded map series with translucent ink, darker than any ramp step", () => {
    const shaded = spec({
      option: {
        geo: [{ map: "land" }],
        series: [{ type: "map", map: "salt", name: "salt caverns", itemStyle: { borderWidth: 0.5 }, data: [{ name: "a", value: 3 }] }],
        visualMap: { type: "continuous", min: 0, max: 10, seriesIndex: [0], colorKey: { dimension: "value", value: "sequential" } },
      },
      datasets: {},
      maps: { land: { type: "FeatureCollection", features: [] }, salt: { type: "FeatureCollection", features: [] } },
    })
    const out = bindFigure(shaded, { colorFor, nameFor: (n) => n, theme }).option as { series: Array<{ itemStyle: Record<string, unknown> }> }
    expect(out.series[0].itemStyle).toEqual({ borderWidth: 0.5, borderColor: "rgba(18,52,86,0.35)" })
  })

  it("leaves the context to ECharts on a theme without map tokens", () => {
    const { map: _map, ...bare } = theme
    const out = bindFigure(input(), { colorFor, nameFor: (n) => n, theme: bare }).option as {
      geo: Array<{ itemStyle: Record<string, unknown> }>
      series: Array<{ itemStyle?: Record<string, unknown>; lineStyle?: Record<string, unknown> }>
    }
    expect(out.geo[0].itemStyle).toEqual({ borderWidth: 0, areaColor: "#eeeeee", borderColor: "#bbbbbb" })
    expect(out.series[0].itemStyle).toEqual({ borderWidth: 0 })
    expect(out.series[2].lineStyle).toEqual({ width: 1.1, opacity: 1 })
  })
})

describe("fitMapHeight", () => {
  const map = { windowAspect: 0.5, frame: { top: 8, bottom: 44, left: 8, right: 8 } }

  it("sizes the card from the width and the window's aspect plus the frame", () => {
    expect(fitMapHeight(map, 704, 360)).toBe(Math.round((704 - 16) * 0.5 + 52))
    expect(fitMapHeight(map, 1200, 360)).toBe(Math.round((1200 - 16) * 0.5 + 52))
    expect(fitMapHeight({ windowAspect: 3 }, 1200, 360)).toBe(MAP_MAX_HEIGHT)
  })

  it("leaves other figures at their own height", () => {
    expect(fitMapHeight({ series: [{ type: "bar" }] }, 1200, 360)).toBe(360)
    expect(fitMapHeight({ windowAspect: "wide" }, 1200, 360)).toBe(360)
  })

  it("binds a map's slot height from the bound width", () => {
    const input = spec({ option: { ...map, geo: [{ map: "land" }], series: [] }, datasets: {}, maps: { land: { type: "FeatureCollection", features: [] } }, height: 300 })
    expect(bindFigure(input, { colorFor: () => undefined, nameFor: (n) => n }, { width: 1000 }).height).toBe(Math.round(984 * 0.5 + 52))
  })
})

describe("bindFigure resource map overlays", () => {
  const theme = {
    categorical: ["#111111"],
    sequential: ["#000000", "#ffffff"],
    diverging: ["#000000", "#ffffff"],
    ink: "#123456",
    muted: "#888888",
    grid: "#dddddd",
    axis: "#cccccc",
    land: "#eeeeee",
    landBorder: "#bbbbbb",
    surface: "#fafafa",
    steel: "#9a9a9a",
    steelLight: "#c9c9c9",
    pale: "#e8e8e8",
    accents: ["#111111"],
    sectors: { Other: "#c9c9c9" },
    map: {
      land: "#f7f5ee",
      water: "#d3e2ec",
      forest: "#cbdbc2",
      builtUp: "#cecbc5",
      river: "#9fc2d9",
      motorway: "#a08f7c",
      trunk: "#b9ada0",
      rail: "#a39d94",
      coast: "#6b665f",
      stateBorder: "#7a7a7a",
      countryBorder: "#3d3d3d",
      place: "#0b1f45",
      excluded: "#e4e4e0",
      ac380: "#c62828",
    },
    ramps: { onwind: ["#dbe6f6", "#a9c3ea", "#6f97d6", "#3b6cc0", "#173f86"] },
  }
  const dark = { ...theme, surface: "#18181b" }
  const colorFor = (name: string) => ({ gas: "#e05b09", "DE0 0AC": "#1f4e79" })[name]
  const maps = { land: { type: "FeatureCollection", features: [] } }
  type Rendered = { type: string; shape?: Record<string, number>; style?: Record<string, unknown>; children?: Rendered[] }
  type Renderer = (params: { dataIndex: number }, api: { value: (d: number) => number; coord: (p: number[]) => number[]; visual: (k: string) => string }) => Rendered
  // a geo of 10 px per degree, lat down the page
  const near = (actual: Record<string, unknown> | undefined, expected: Record<string, number>) => {
    for (const [key, value] of Object.entries(expected)) expect(actual?.[key]).toBeCloseTo(value, 6)
  }
  const api = (values: number[]) => ({
    value: (d: number) => values[d],
    coord: ([lon, lat]: number[]) => [lon * 10, (60 - lat) * 10],
    visual: () => "#3b6cc0",
  })

  it("colours a piecewise visualMap's bands from the named ramp and its excluded piece from the map token", () => {
    const input = spec({
      option: {
        geo: [{ map: "land", mapRole: "land" }],
        series: [{ type: "custom", coordinateSystem: "geo", customKind: "cells", cellSize: 0.3, name: "cells", data: [] }],
        visualMap: {
          type: "piecewise",
          seriesIndex: [0],
          showLabel: true,
          colorKey: { dimension: "value", value: "ramp:onwind" },
          pieces: [
            { lte: 0, label: "Excluded", mapRole: "excluded" },
            { gt: 0, lt: 20, label: "0–20%" },
            { gte: 20, lt: 40, label: "20–40%" },
            { gte: 40, lt: 60, label: "40–60%" },
            { gte: 60, lt: 80, label: "60–80%" },
            { gte: 80, label: "80% and over" },
          ],
        },
      },
      datasets: {},
      maps,
    })
    const out = bindFigure(input, { colorFor, nameFor: (n) => n, theme }).option as {
      visualMap: { pieces: Array<{ color: string; label: string }>; formatter?: unknown; textStyle: { color: string } }
    }
    expect(out.visualMap.pieces.map((p) => p.color)).toEqual(["#e4e4e0", "#dbe6f6", "#a9c3ea", "#6f97d6", "#3b6cc0", "#173f86"])
    expect(out.visualMap.pieces.map((p) => p.label)[1]).toBe("0–20%")
    expect(out.visualMap.formatter).toBeUndefined() // the pieces keep their own labels
    expect(out.visualMap.textStyle.color).toBe("#123456") // the key reads in ink
    // an unknown ramp falls back to the sequential one
    const other = structuredClone(input)
    ;(other.option.visualMap as { colorKey: { value: string } }).colorKey.value = "ramp:nowhere"
    const fallback = bindFigure(other, { colorFor, nameFor: (n) => n, theme }).option as { visualMap: { pieces: Array<{ color: string }> } }
    expect(fallback.visualMap.pieces[1].color).toBe("#000000")
    expect(fallback.visualMap.pieces[5].color).toBe("#ffffff")
  })

  it("draws a weather cell as a rectangle through the geo, its label at the top-left in a colour that reads on the band", () => {
    const input = spec({
      option: {
        geo: [{ map: "land", mapRole: "land" }],
        series: [
          {
            type: "custom",
            coordinateSystem: "geo",
            customKind: "cells",
            cellSize: 0.3,
            cellBorder: 0.8,
            cellWindow: [9.8, 60, 20, 50],
            name: "cells",
            data: [
              { name: "a", value: [10, 54, 32.4, 0.74], label: "32" },
              { name: "b", value: [10.3, 54, 12.0, 0.28] },
            ],
          },
        ],
      },
      datasets: {},
      maps,
    })
    // a geo of 100 px per degree, so a 0.3° cell is 30 px a side
    const wide = (values: number[], fill: string) => ({
      value: (d: number) => values[d],
      coord: ([lon, lat]: number[]) => [lon * 100, (60 - lat) * 100],
      visual: () => fill,
    })
    const out = bindFigure(input, { colorFor, nameFor: (n) => n, theme }).option as { series: Array<{ renderItem: Renderer }> }
    const render = out.series[0].renderItem
    expect(typeof render).toBe("function")
    const labelled = render({ dataIndex: 0 }, wide([10, 54, 32.4, 0.74], "#3b6cc0"))
    expect(labelled.type).toBe("group")
    const [rect, text] = labelled.children ?? []
    expect(rect.type).toBe("rect")
    near(rect.shape, { x: 985, y: 585, width: 30, height: 30 })
    expect(rect.style).toMatchObject({ fill: "#3b6cc0", stroke: "#fafafa", lineWidth: 0.8, opacity: 0.74 })
    expect(text.type).toBe("text")
    expect(text.style).toMatchObject({ text: "32", fill: "#ffffff", align: "left", verticalAlign: "top" })
    near(text.style, { x: 988, y: 588 })
    // on a light band the number is ink; on the dark theme, where the ramps run light at the top, the card ground
    const [, onLight] = render({ dataIndex: 0 }, wide([10, 54, 32.4, 0.74], "#dbe6f6")).children ?? []
    expect(onLight.style?.fill).toBe("#123456")
    const night = bindFigure(input, { colorFor, nameFor: (n) => n, theme: dark }).option as { series: Array<{ renderItem: Renderer }> }
    const [, onPale] = night.series[0].renderItem({ dataIndex: 0 }, wide([10, 54, 32.4, 0.74], "#a9c8f5")).children ?? []
    expect(onPale.style?.fill).toBe("#18181b")
    const [, onDeep] = night.series[0].renderItem({ dataIndex: 0 }, wide([10, 54, 32.4, 0.74], "#1f3350")).children ?? []
    expect(onDeep.style?.fill).toBe("#123456")
    const faded = render({ dataIndex: 1 }, wide([10.3, 54, 12.0, 0.28], "#3b6cc0"))
    expect(faded.type).toBe("rect")
    expect(faded.style?.opacity).toBe(0.28)
    // a cell the window's west edge (9.8°) cuts to a sliver keeps no number; one wholly outside draws nothing
    const sliver = render({ dataIndex: 0 }, wide([9.75, 54, 32.4, 0.74], "#3b6cc0"))
    expect(sliver.type).toBe("rect")
    near(sliver.shape, { x: 980, width: 10 })
    const outside = render({ dataIndex: 0 }, wide([9.5, 54, 32.4, 0.74], "#3b6cc0"))
    expect(outside).toEqual({ type: "group", children: [] })
  })

  it("pins an image to its box and picks the dark one on a dark theme", () => {
    const input = spec({
      option: {
        geo: [{ map: "land", mapRole: "land" }],
        series: [
          {
            type: "custom",
            coordinateSystem: "geo",
            customKind: "image",
            mapRole: "raster",
            silent: true,
            data: [{ value: [7.5, 55.3, 11.6, 53.2], light: "data:light", dark: "data:dark" }],
          },
        ],
      },
      datasets: {},
      maps,
    })
    const light = bindFigure(input, { colorFor, nameFor: (n) => n, theme }).option as { series: Array<{ renderItem: Renderer }> }
    const drawn = light.series[0].renderItem({ dataIndex: 0 }, api([]))
    expect(drawn.type).toBe("image")
    expect(drawn.style?.image).toBe("data:light")
    near(drawn.style, { x: 75, y: 47, width: 41, height: 21 })
    const night = bindFigure(input, { colorFor, nameFor: (n) => n, theme: dark }).option as { series: Array<{ renderItem: Renderer }> }
    expect(night.series[0].renderItem({ dataIndex: 0 }, api([])).style?.image).toBe("data:dark")
  })

  it("colours plant and substation dots by their key with a border of the card ground, and grid strokes by role", () => {
    const input = spec({
      option: {
        geo: [{ map: "land", mapRole: "land" }],
        series: [
          { type: "scatter", coordinateSystem: "geo", name: "gas", colorKey: { dimension: "plant_kind", value: "gas" }, itemStyle: { opacity: 0.9, borderWidth: 0.8 }, data: [] },
          { type: "scatter", coordinateSystem: "geo", name: "DE0 0AC", colorKey: { dimension: "model_bus", value: "DE0 0AC" }, itemStyle: { opacity: 1, borderWidth: 1 }, data: [] },
          { type: "lines", coordinateSystem: "geo", name: "ac380Casing", mapRole: "ac380Casing", lineStyle: { opacity: 1 }, data: [] },
          { type: "lines", coordinateSystem: "geo", name: "ac380", mapRole: "ac380", lineStyle: { opacity: 1 }, data: [{ coords: [[1, 2], [3, 4]], lineStyle: { width: 2.2 } }] },
        ],
      },
      datasets: {},
      maps,
    })
    const out = bindFigure(input, { colorFor, nameFor: (n) => n, theme }).option as {
      series: Array<{ itemStyle?: Record<string, unknown>; lineStyle?: Record<string, unknown>; data?: Array<{ lineStyle: Record<string, unknown> }> }>
    }
    expect(out.series[0].itemStyle).toEqual({ opacity: 0.9, borderWidth: 0.8, color: "#e05b09", borderColor: "#fafafa" })
    expect(out.series[1].itemStyle).toEqual({ opacity: 1, borderWidth: 1, color: "#1f4e79", borderColor: "#fafafa" })
    expect(out.series[2].lineStyle).toEqual({ opacity: 1, color: "#fafafa" })
    expect(out.series[3].lineStyle).toEqual({ opacity: 1, color: "#c62828" })
    expect(out.series[3].data?.[0].lineStyle).toEqual({ width: 2.2 }) // the width per line stays
  })

  it("parts a choropleth's regions on the card ground, inks each value against its band and keeps the band on hover", () => {
    const region = (name: string, value: number, label?: string) => ({
      name,
      value,
      ...(label ? { label: { show: true, formatter: label }, emphasis: { label: { show: true } } } : {}),
    })
    const input = spec({
      option: {
        geo: [{ map: "land", mapRole: "land" }],
        series: [
          { type: "map", map: "osm:water", mapRole: "water", data: [] },
          {
            type: "map",
            map: "choropleth:cf",
            regionEdge: "surface",
            itemStyle: { borderWidth: 0.7, opacity: 0.92 },
            emphasis: { disabled: false, itemStyle: { borderWidth: 1.6 } },
            data: [region("light", 5, "5"), region("dark", 85, "85"), region("out", -1)],
          },
        ],
        visualMap: {
          type: "piecewise",
          seriesIndex: [1],
          colorKey: { dimension: "value", value: "ramp:onwind" },
          pieces: [
            { lt: 0, label: "Not in the model", mapRole: "excluded" },
            { gte: 0, lt: 20, label: "under 20%" },
            { gte: 20, lt: 40, label: "20–40%" },
            { gte: 40, lt: 60, label: "40–60%" },
            { gte: 60, lt: 80, label: "60–80%" },
            { gte: 80, label: "80% and over" },
          ],
        },
      },
      datasets: {},
      maps,
    })
    type Item = { label?: Record<string, unknown>; emphasis?: { itemStyle?: Record<string, unknown>; label?: Record<string, unknown> } }
    const bound = (style: typeof theme) =>
      bindFigure(input, { colorFor, nameFor: (n) => n, theme: style }).option as {
        series: Array<{ itemStyle: Record<string, unknown>; emphasis: { itemStyle: Record<string, unknown> }; data: Item[] }>
      }
    const out = bound(theme)
    const regions = out.series[1]
    expect(regions.itemStyle.borderColor).toBe("#fafafa") // the seams take the card ground
    expect(regions.emphasis.itemStyle).toEqual({ borderWidth: 1.6, borderColor: "#123456" })
    const [pale, deep, left] = regions.data
    expect(pale.label?.color).toBe("#123456")
    expect(deep.label?.color).toBe("#ffffff")
    expect(deep.emphasis?.label?.color).toBe("#ffffff")
    expect(pale.emphasis?.itemStyle?.areaColor).toBe("#dbe6f6") // hover keeps the band
    expect(deep.emphasis?.itemStyle?.areaColor).toBe("#173f86")
    expect(left.emphasis?.itemStyle?.areaColor).toBe("#e4e4e0")
    expect(left.label).toBeUndefined()
    // on the dark theme a light band takes the card ground, a dark one the (light) ink
    const night = bound(dark).series[1].data
    expect(night[0].label?.color).toBe("#18181b")
    expect(night[1].label?.color).toBe("#123456")
  })

  it("picks the first piece that holds a value, as ECharts does", () => {
    const pieces = [{ lt: 0 }, { gte: 0, lt: 10 }, { gte: 10, lte: 20 }, { gt: 20 }]
    expect(pieceFor(pieces, -1)).toBe(pieces[0])
    expect(pieceFor(pieces, 0)).toBe(pieces[1])
    expect(pieceFor(pieces, 10)).toBe(pieces[2])
    expect(pieceFor(pieces, 20)).toBe(pieces[2])
    expect(pieceFor(pieces, 20.5)).toBe(pieces[3])
    expect(pieceFor([{ gte: 0, lt: 1 }], 5)).toBeUndefined()
  })

  it("edges the model regions in the colour of the role they name", () => {
    const input = spec({
      option: {
        geo: [
          { map: "land", mapRole: "land" },
          { map: "land", itemStyle: { areaColor: "transparent", borderWidth: 0.8 }, borderRole: "stateBorder" },
        ],
        series: [],
      },
      datasets: {},
      maps,
    })
    const out = bindFigure(input, { colorFor, nameFor: (n) => n, theme }).option as { geo: Array<{ itemStyle: Record<string, unknown> }> }
    expect(out.geo[1].itemStyle).toMatchObject({ areaColor: "transparent", borderColor: "#7a7a7a", borderWidth: 0.8 })
  })
})

describe("fitBandKeys", () => {
  const key = () => ({
    type: "piecewise",
    orient: "horizontal",
    left: 8,
    itemWidth: 26,
    itemHeight: 14,
    itemGap: 10,
    textGap: 5,
    textStyle: { fontSize: 12 },
    text: ["faded: no land open to onshore wind", "Capacity factor"],
    pieces: [
      { label: "under 24%" },
      { label: "24–30%" },
      { label: "30–36%" },
      { label: "36–42%" },
      { label: "42% and over" },
    ],
  })

  it("leaves a key that fits the card alone", () => {
    const option = { visualMap: [key()] }
    fitBandKeys(option, 1400)
    expect(option.visualMap[0]).toEqual(key())
  })

  it("sheds the title, then the end bands' words, then size, then the note on a narrow card", () => {
    const narrow = { visualMap: [key()] }
    fitBandKeys(narrow, 560)
    expect(narrow.visualMap[0].text).toEqual(["faded: no land open to onshore wind", ""])
    const narrower = { visualMap: [key()] }
    fitBandKeys(narrower, 380)
    const fitted = narrower.visualMap[0]
    expect(fitted.text).toEqual(["", ""])
    expect(fitted.pieces.map((p) => p.label)).toEqual(["< 24%", "24–30%", "30–36%", "36–42%", "42%+"])
    expect(fitted.itemWidth).toBe(16)
    expect(fitted.textStyle.fontSize).toBe(11)
  })
})

describe("bindFigure value axis units", () => {
  const bind = (yAxis: Record<string, unknown>[], unit: string | null, values: number[]) =>
    bindFigure(
      {
        version: 1,
        unit,
        option: {
          grid: yAxis.map(() => ({})),
          xAxis: yAxis.map((_, i) => ({ type: "category", data: ["a"], gridIndex: i })),
          yAxis: yAxis.map((axis, i) => ({ type: "value", gridIndex: i, ...axis })),
          series: values.map((v, i) => ({ type: "bar", name: `s${i}`, xAxisIndex: i, yAxisIndex: i, data: [v] })),
        },
        datasets: {},
      } as FigureSpec,
      { colorFor: () => "#123456" } as unknown as FigureStyle,
    ).option as { yAxis: Array<{ name: string; axisLabel: { formatter: (v: number) => string } }> }

  it("scales a panel whose name is hidden in the chart's unit, as the named one", () => {
    const out = bind([{ name: "MW" }, { name: "" }], "MW", [40000, 30000])
    expect(out.yAxis[0].name).toBe("GW")
    expect(out.yAxis[1].name).toBe("")
    expect(out.yAxis[1].axisLabel.formatter(30000)).toBe("30")
  })

  it("letters large ticks in words when no prefix can move the unit", () => {
    const out = bind([{ name: "" }], null, [40000])
    expect(out.yAxis[0].axisLabel.formatter(40000)).toBe("40k")
    const money = bind([{ name: "EUR" }], "EUR", [2.5e9])
    expect(money.yAxis[0].name).toBe("EUR")
    expect(money.yAxis[0].axisLabel.formatter(2e9)).toBe("2bn")
    const small = bind([{ name: "" }], null, [900])
    expect(small.yAxis[0].axisLabel.formatter(900)).toBe("900")
  })
})

describe("bindFigure comparisons", () => {
  const theme = {
    categorical: ["#111111", "#222222"],
    sequential: ["#f0f0f0", "#e0e0e0", "#a0a0a0", "#606060", "#202020"],
    diverging: ["#0000ff", "#f0f0f0", "#ff0000"],
    ink: "#123456",
    muted: "#888888",
    grid: "#dddddd",
    axis: "#cccccc",
    land: "#eeeeee",
    landBorder: "#bbbbbb",
    surface: "#fafafa",
    steel: "#9a9a9a",
    steelLight: "#c9c9c9",
    pale: "#e8e8e8",
    accents: ["#111111"],
    sectors: { Power: "#2563a6", Other: "#c9c9c9" },
  }
  const names = (name: string, dimension?: string) => (dimension === "network" ? `Scenario ${name}` : name)
  const style: FigureStyle = { theme, colorFor: () => "#abcdef", nameFor: names }

  it("names an axis by the dimension it declares", () => {
    const input = spec({
      option: {
        xAxis: { type: "category", data: ["a", "b"], dimension: "network" },
        yAxis: { type: "value" },
        series: [{ type: "bar", name: "Power", colorKey: { dimension: "sector", value: "Power" }, data: [1, 2] }],
      },
      datasets: {},
    })
    const out = bindFigure(input, style).option as { xAxis: { axisLabel: { formatter: (v: string) => string } } }
    expect(out.xAxis.axisLabel.formatter("a")).toBe("Scenario a")
  })

  it("inks the net totals and letters them in the axis scale", () => {
    const input = spec({
      option: {
        xAxis: { type: "category", data: ["a", "b"] },
        yAxis: { type: "value", name: "MWh" },
        series: [
          { type: "bar", name: "Power", stack: "total", colorKey: { dimension: "sector", value: "Power" }, data: [2e6, 3e6] },
          { type: "scatter", name: "net total", role: "total", label: { show: true }, data: [2e6, { value: -1e6 }] },
        ],
      },
      datasets: {},
    })
    const out = bindFigure(input, style).option as {
      series: Array<{ itemStyle?: { color?: string }; label?: { formatter?: (p: { value: unknown }) => string } }>
    }
    const totals = out.series[1]
    expect(totals.itemStyle?.color).toBe("#123456")
    expect(totals.label?.formatter?.({ value: 2e6 })).toBe("2")
  })

  it("letters a waterfall step with its signed change and keeps its footing silent", () => {
    const input = spec({
      option: {
        xAxis: { type: "category", data: ["a", "Power", "b"] },
        yAxis: { type: "value", name: "t" },
        tooltip: { trigger: "item" },
        series: [
          { type: "bar", name: "base", role: "base", stack: "bridge", data: [0, 80, 0] },
          {
            type: "bar",
            name: "change",
            role: "step",
            stack: "bridge",
            colorBy: "data",
            label: { show: true },
            data: [
              { name: "a", value: 100, delta: 100, total: true, colorKey: { dimension: "network", value: "a" } },
              { name: "Power", value: 20, delta: -20, colorKey: { dimension: "sector", value: "Power" } },
              { name: "b", value: 80, delta: 80, total: true, colorKey: { dimension: "network", value: "b" } },
            ],
          },
        ],
      },
      datasets: {},
    })
    const out = bindFigure(input, style).option as {
      series: Array<{ itemStyle?: { color?: string }; label?: { formatter?: (p: { data: unknown }) => string } }>
    }
    expect(out.series[0].itemStyle?.color).toBe("transparent")
    const label = out.series[1].label?.formatter
    expect(label?.({ data: { delta: -20 } })).toBe("−20")
    expect(label?.({ data: { delta: 100, total: true } })).toBe("100")
  })

  it("letters money changes in words", () => {
    expect(stepLabel({ delta: 2.5e9 }, 1, (v) => `${v / 1e9}bn`)).toBe("+2.5bn")
    expect(stepLabel({}, 1)).toBe("")
  })
})

describe("hovers and names by the naming convention", () => {
  // what chartStyle does: a display name per id, and the name before the convention
  const DISPLAY: Record<string, string> = {
    "low voltage": "Distribution grid",
    "electricity distribution grid": "Distribution grid",
    onwind: "Onshore wind",
    "oil primary": "Oil primary",
    "oil refining": "Oil refining",
    "oil primary supply": "Oil primary supply",
    oil: "Oil",
  }
  const PLAIN: Record<string, string> = { "low voltage": "Low voltage", "electricity distribution grid": "Electricity distribution grid" }
  const convention: FigureStyle = {
    colorFor: () => undefined,
    nameFor: (n) => DISPLAY[n] ?? n,
    plainNameFor: (n) => PLAIN[n] ?? DISPLAY[n] ?? n,
  }
  type Tip = { tooltip: { formatter: (p: unknown) => string } }

  it("keeps the names before the convention for two ids it letters alike in one chart", () => {
    const bars = (...names: string[]) =>
      spec({
        option: {
          legend: {},
          series: names.map((name) => ({ type: "bar", name, colorKey: { dimension: "carrier", value: name }, data: [1] })),
        },
        datasets: {},
      })
    const both = bindFigure(bars("low voltage", "electricity distribution grid", "onwind"), convention).option as {
      legend: { formatter: (n: string) => string }
    }
    expect(both.legend.formatter("low voltage")).toBe("Low voltage")
    expect(both.legend.formatter("electricity distribution grid")).toBe("Electricity distribution grid")
    expect(both.legend.formatter("onwind")).toBe("Onshore wind")
    const one = bindFigure(bars("low voltage", "onwind"), convention).option as { legend: { formatter: (n: string) => string } }
    expect(one.legend.formatter("low voltage")).toBe("Distribution grid")
  })

  // one case per series type: the name once, money in word steps, energy in its SI scale
  const valueAxis = (name: string) => ({ xAxis: { type: "category", data: ["DE"] }, yAxis: { type: "value", name } })
  it.each([
    {
      what: "a bar, item-triggered",
      option: { ...valueAxis("EUR"), tooltip: { trigger: "item" }, series: [{ type: "bar", name: "onwind", data: [2.5e9] }] },
      params: { seriesIndex: 0, seriesName: "onwind", seriesType: "bar", name: "DE", value: 2.5e9 },
      shows: "Onshore wind · DE <b>2.5 bn</b> EUR",
    },
    {
      what: "a bar, axis-triggered",
      option: { ...valueAxis("EUR"), tooltip: { trigger: "axis" }, series: [{ type: "bar", name: "onwind", data: [2.5e9] }] },
      params: [{ seriesIndex: 0, seriesName: "onwind", seriesType: "bar", value: 2.5e9, axisValueLabel: "DE", axisType: "xAxis.category" }],
      shows: `DE<div data-series="0">Onshore wind <b>2.5 bn</b> EUR</div>`,
    },
    {
      what: "a line in energy, axis-triggered",
      option: { ...valueAxis("MWh"), tooltip: { trigger: "axis" }, series: [{ type: "line", name: "onwind", data: [1.5e6] }] },
      params: [{ seriesIndex: 0, seriesName: "onwind", seriesType: "line", value: 1.5e6, axisValueLabel: "DE", axisType: "xAxis.category" }],
      shows: `DE<div data-series="0">Onshore wind <b>1.5</b> TWh</div>`,
    },
    {
      what: "a price under a thousand",
      option: { ...valueAxis("EUR/MWh"), tooltip: { trigger: "item" }, series: [{ type: "bar", name: "onwind", data: [120.456] }] },
      params: { seriesIndex: 0, seriesName: "onwind", seriesType: "bar", name: "DE", value: 120.456 },
      shows: "Onshore wind · DE <b>120</b> EUR/MWh",
    },
    {
      what: "a segment of a stacked bar",
      option: {
        ...valueAxis("EUR"),
        tooltip: { trigger: "item" },
        series: ["onwind", "solar"].map((name) => ({ type: "bar", name, stack: "total", data: [2.5e9] })),
      },
      params: { seriesIndex: 1, seriesName: "solar", seriesType: "bar", name: "DE", value: 1.234e10, marker: "●" },
      shows: "DE<br/>●solar <b>12.3 bn</b> EUR",
    },
    {
      what: "a map's pie slice, through its template",
      option: {
        geo: {},
        tooltip: { trigger: "item", formatter: "{b} · {a}: {q}" },
        series: [{ type: "pie", name: "DE0 1", coordinateSystem: "geo", data: [{ name: "solar", value: 12345 }] }],
      },
      unit: "MW",
      params: { seriesIndex: 0, seriesName: "DE0 1", seriesType: "pie", name: "solar", value: 12345, percent: 40 },
      shows: "solar · DE0 1: <b>12.3</b> GW",
    },
    {
      what: "a pie slice",
      option: { tooltip: { trigger: "item" }, series: [{ type: "pie", name: "Supply", data: [{ name: "onwind", value: 3 }] }] },
      params: { seriesIndex: 0, seriesName: "Supply", seriesType: "pie", name: "onwind", value: 3, percent: 40 },
      shows: "Onshore wind <b>3</b> (40%)",
    },
    {
      what: "a dot on a dot row",
      option: {
        xAxis: { type: "value", name: "EUR/MWh" },
        yAxis: { type: "category", data: ["onwind"] },
        tooltip: { trigger: "item" },
        series: [{ type: "scatter", name: "2030", encode: { x: 1, y: 0 }, data: [["onwind", 61.5]] }],
      },
      params: { seriesIndex: 0, seriesName: "2030", seriesType: "scatter", value: ["onwind", 61.5], encode: { x: [1], y: [0] } },
      shows: "2030 · Onshore wind <b>61.5</b> EUR/MWh",
    },
  ] as { what: string; option: Record<string, unknown>; params: unknown; shows: string; unit?: string }[])(
    "names $what once, with its amount scaled",
    ({ option, params, shows, unit }) => {
      const out = bindFigure({ ...spec({ option, datasets: {} }), unit }, convention).option as unknown as Tip
      expect(out.tooltip.formatter(params)).toBe(shows)
    },
  )

  it("letters a broken axis where its scale resumes, not the foot the break starts from", () => {
    const option = { xAxis: { type: "category", data: ["a"] }, yAxis: { type: "value", name: "EUR" }, series: [{ type: "bar", data: [1.6e11] }] }
    const bound = bindFigure(spec({ option, datasets: {} }), convention).option as unknown as {
      yAxis: { axisLabel: { formatter: (v: number, i?: number, extra?: { break?: { type: string } }) => string } }
    }
    const tick = bound.yAxis.axisLabel.formatter
    expect(tick(1e9, 1, { break: { type: "start" } })).toBe("")
    expect(tick(1.59e11, 2, { break: { type: "end" } })).toBe("159bn")
    expect(tick(1.6e11, 3)).toBe("160bn")
  })

  it("bolds the row of the series under the pointer in an axis card", () => {
    const option = {
      ...valueAxis("MWh"),
      tooltip: { trigger: "axis" },
      series: ["onwind", "solar"].map((name) => ({ type: "line", name, stack: "s", areaStyle: {}, emphasis: { focus: "series" }, data: [1e6] })),
    }
    const bound = bindFigure(spec({ option, datasets: {} }), convention).option as unknown as Tip & {
      series: Array<{ triggerLineEvent?: boolean }>
    }
    // an area reports the hover, which ECharts keeps off for a line by default
    expect(bound.series.map((s) => s.triggerLineEvent)).toEqual([true, true])
    const rows = ["onwind", "solar"].map((name, seriesIndex) => ({
      seriesIndex,
      seriesName: name,
      seriesType: "line",
      value: 1e6,
      axisValueLabel: "DE",
      axisType: "xAxis.category",
    }))
    hoverStateFor(bound).series = 1
    expect(bound.tooltip.formatter(rows)).toBe(
      `DE<div data-series="0">Onshore wind <b>1</b> TWh</div>` +
        `<div data-series="1" style="font-weight:600">solar <b>1</b> TWh</div>`,
    )
  })

  const sankey = (width?: number) => {
    const input: FigureSpec = {
      version: 1,
      unit: "MWh",
      option: {
        tooltip: { trigger: "item" },
        series: [
          {
            type: "sankey",
            name: "Energy",
            left: 28,
            right: 28,
            data: [
              { name: "oil primary", value: 3.69e8, members: ["oil primary supply", "oil refining"] },
              { name: "oil", value: 3.61e8 },
              { name: "electricity distribution grid connection point", value: 1e6 },
            ],
            links: [
              { source: "oil primary", target: "oil", value: 3.61e8 },
              { source: "oil", target: "electricity distribution grid connection point", value: 1e6 },
            ],
            label: { overflow: "truncate", width: 150 },
          },
        ],
      },
      datasets: {},
    }
    return bindFigure(input, convention, { width }).option as unknown as Tip & {
      series: Array<{
        label: { width: number; formatter: (p: unknown) => string }
        emphasis: { label: { formatter: (p: unknown) => string } }
      }>
    }
  }

  it("names a sankey node once, says what its chain took in, and letters a link by its two ends", () => {
    const out = sankey()
    const node = { name: "oil primary", value: 3.69e8, data: { name: "oil primary", members: ["oil primary supply", "oil refining"] } }
    expect(out.tooltip.formatter({ ...node, seriesIndex: 0, seriesName: "Energy", seriesType: "sankey", dataType: "node" })).toBe(
      'Oil primary <b>369</b> TWh<br/><span style="opacity:.65;font-size:.9em">via Oil primary supply, Oil refining</span>',
    )
    const link = { source: "oil primary", target: "oil", value: 3.61e8 }
    const tip = out.tooltip.formatter({ seriesIndex: 0, seriesName: "Energy", seriesType: "sankey", dataType: "edge", name: "oil primary > oil", value: 3.61e8, data: link })
    expect(tip).toBe("Oil primary → Oil <b>361</b> TWh")
  })

  it("wraps a long sankey name onto two lines of its column room, and the hover card shows it whole", () => {
    const out = sankey(300)
    const room = out.series[0].label.width
    expect(room).toBeLessThan(150)
    const long = "electricity distribution grid connection point"
    const lines = out.series[0].label.formatter({ name: long, value: 1e6 }).split("\n")
    // two lines of name, then the amount row
    expect(lines).toHaveLength(3)
    expect(lines[2]).toBe("{amount|1 TWh}")
    for (const line of lines.slice(0, 2)) expect(textWidth(line, FONT_SIZE)).toBeLessThanOrEqual(room)
    expect(lines[1].endsWith("…")).toBe(true)
    const card = out.series[0].emphasis.label.formatter({ name: "oil primary", value: 3.69e8, data: { name: "oil primary", members: ["oil refining"] } })
    expect(card).toBe("Oil primary\n{amount|369 TWh}\n{amount|via Oil refining}")
  })

  it("letters no amount on the hover card of a structure-only sankey", () => {
    const input: FigureSpec = {
      version: 1,
      option: {
        series: [{ type: "sankey", amounts: false, data: [{ name: "oil", value: 3 }], links: [], label: { width: 150 } }],
      },
      datasets: {},
    }
    const out = bindFigure(input, convention).option as { series: Array<{ emphasis: { label: { formatter: (p: unknown) => string } } }> }
    expect(out.series[0].emphasis.label.formatter({ name: "oil", value: 3, data: { name: "oil" } })).toBe("Oil")
  })

  it("wraps at words and keeps a name that fits on one line", () => {
    expect(wrapLabel("Oil", 40)).toBe("Oil")
    expect(wrapLabel("District heat", Infinity)).toBe("District heat")
    const wrapped = wrapLabel("Solid biomass for industry", textWidth("Solid biomass", FONT_SIZE))
    expect(wrapped).toBe("Solid biomass\nfor industry")
    // a tight column takes a third line before it cuts
    const room = textWidth("individual", FONT_SIZE)
    expect(wrapLabel("Urban individual air heat pump", room, 3)).toBe("Urban\nindividual\nair heat…")
    expect(wrapLabel("Urban individual air heat pump", room, 3).split("\n").every((l) => textWidth(l, FONT_SIZE) <= room)).toBe(true)
  })
})
