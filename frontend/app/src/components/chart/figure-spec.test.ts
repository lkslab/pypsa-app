import { describe, expect, it, vi } from "vitest"
import type { ECharts } from "echarts"
import { bindFigure, breakAtHyphens, figureColorings, LABELS_AT_REST, probeTooltip, type FigureSpec, type FigureStyle, fitGraphHeight, GRAPH_LAYOUT_WIDTH, GRAPH_MAX_HEIGHT } from "./figure-spec"
import { formatQuantity } from "./format"
import { AMOUNT_SIZE, FONT_SIZE, textWidth } from "./house-style"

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
    expect(html).toContain("12.35")
    expect(html).toContain("GW")
    // the raw id is shown only as the muted tail after its display name, never in its place
    expect(html).toMatch(/Onshore Wind <span[^>]*>onwind<\/span>/)
    expect(html.replace(/<span[^>]*>onwind<\/span>/g, "")).not.toContain("onwind")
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
    expect(html).toContain("<b>120.5</b> EUR/MWh")
    expect(html).toContain("<b>60</b> GW")
    expect(html).not.toContain("Share of hours")
    expect(html).not.toContain("/ 0")
    // An item-triggered point (a scatter) still shows both of its numbers.
    const single = out.tooltip.formatter({ ...point(0, "DE", 1), seriesIndex: undefined })
    expect(single).toContain("120.5 / 0")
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
    const lines = out.tooltip.formatter([point(0, "upper", 1), point(1, "lower", 2)]).split("<br/>")
    expect(lines[0]).toBe("2025-04-21 21:00:00")
    expect(lines[1]).toBe("upper <b>-0.02</b> EUR/MWh")
    expect(lines[2]).toBe("lower <b>-0.01</b> EUR/MWh")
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
    // the display name, then the network's own id in muted type, then the template's tail
    expect(html).toMatch(/^Onshore Wind <span[^>]*>onwind<\/span>: 3 TWh \(40%\)$/)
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
    expect(out.tooltip.formatter({ name: "onwind", value: 3 })).toMatch(/^Onshore Wind <span[^>]*>onwind<\/span>: 3 bn EUR\/a$/)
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
    expect(tip).toContain("2,500,000,000</b> EUR")
    expect(tip).toContain("(60 %)")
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
    expect(out.series[0].itemStyle).toEqual({ color: "#e0577a", areaColor: "#e0577a", borderColor: "#fafafa" })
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
    // the tooltip keeps the raw unit and its own precision, scaled on its own
    const html = out.tooltip.formatter([
      { seriesName: "total", name: "oil", value: 1.0612e8, marker: "", axisValueLabel: "oil", axisType: "xAxis.category", seriesType: "bar" },
    ])
    expect(html).toContain("<b>106.12</b> Mt CO₂")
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

  it("leaves a value axis in a unit the prefix cannot move as it is", () => {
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
    expect(out.yAxis.axisLabel.formatter(2.5e6)).toBe("2.5e6")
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
