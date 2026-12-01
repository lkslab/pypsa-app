import { describe, expect, it } from "vitest"
import type {
  DefaultLabelFormatterCallbackParams,
  TooltipComponentFormatterCallbackParams,
} from "echarts"
import { SERIES_ROW_ATTRIBUTE } from "@/components/chart/hover-row"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { tooltipCard } from "./theme"
import { axisTooltip, changeLine, formatValue, itemTooltip, numberAt } from "./tooltip"

const point = (
  over: Partial<DefaultLabelFormatterCallbackParams>,
): DefaultLabelFormatterCallbackParams => ({
  componentType: "series",
  componentSubType: "bar",
  componentIndex: 0,
  seriesType: "bar",
  seriesIndex: 0,
  seriesName: "onwind",
  name: "solar",
  dataIndex: 0,
  data: 12.345,
  value: 12.345,
  marker: "<m>",
  $vars: [],
  ...over,
})

function render(formatter: unknown, params: TooltipComponentFormatterCallbackParams): string {
  if (typeof formatter !== "function") throw new Error("no formatter function")
  const out: unknown = formatter(params, "", () => {})
  if (typeof out !== "string") throw new Error("formatter did not return a string")
  return out
}

describe("formatValue", () => {
  it("formats the number with the unit beside it, and marks a missing value", () => {
    expect(formatValue(1234.5, "MWh")).toBe("<b>1.23</b> GWh")
    expect(formatValue(150000, null)).toBe("<b>150,000</b>")
    expect(formatValue(null, "GW")).toBe("<b>–</b>")
  })
})

describe("numberAt", () => {
  it("reads a plain number, a pair's slot, and nothing else", () => {
    expect(numberAt(point({ value: 3 }), 1)).toBe(3)
    expect(numberAt(point({ value: ["2015-01-01T00:00:00", 4.5] }), 1)).toBe(4.5)
    expect(numberAt(point({ value: [0, 1, 7] }), 2)).toBe(7)
    expect(numberAt(point({ value: ["x", null] }), 1)).toBeNull()
    expect(numberAt(point({ value: "x" }), 0)).toBeNull()
  })
})

describe("axisTooltip", () => {
  const names: Record<string, string> = {
    onwind: "Onshore Wind",
    solar: "Solar",
  }
  const theme = chartTheme(false)
  const tooltip = axisTooltip({
    theme,
    pointer: "shadow",
    header: (first) => names[first.name] ?? first.name,
    series: (p) => names[p.seriesName ?? ""] ?? p.seriesName ?? "",
    unit: "GW",
    valueIndex: 1,
  })

  it("shows the display names, the formatted value and the unit, escaped", () => {
    expect(tooltip.trigger).toBe("axis")
    expect(tooltip.axisPointer?.type).toBe("shadow")
    const html = render(tooltip.formatter, [
      point({}),
      point({ seriesName: "<b>", value: 1e-13, marker: "" }),
    ])
    expect(html).toBe(
      'Solar<div data-series="0"><m>Onshore Wind <b>12.3</b> GW</div>' +
        '<div data-series="0">&lt;b&gt; <b>1e-4</b> W</div>',
    )
    expect(html).not.toContain("onwind")
  })

  it("wraps each row in its series index", () => {
    const html = render(tooltip.formatter, [point({ seriesIndex: 2 }), point({ seriesIndex: 5 })])
    const host = document.createElement("div")
    host.innerHTML = html
    const rows = [...host.querySelectorAll(`[${SERIES_ROW_ATTRIBUTE}]`)]
    expect(rows.map((r) => r.getAttribute(SERIES_ROW_ATTRIBUTE))).toEqual(["2", "5"])
  })

  it("sits on the house card", () => {
    expect(tooltip).toMatchObject(tooltipCard(theme))
  })

  it("drops the series label when the series has no name to show", () => {
    const bare = axisTooltip({
      theme,
      pointer: "cross",
      header: () => "h",
      series: () => "",
      unit: null,
      valueIndex: 1,
    })
    expect(render(bare.formatter, [point({ value: 2 })])).toBe(
      'h<div data-series="0"><m><b>2</b></div>',
    )
    expect(render(bare.formatter, point({ value: 2 }))).toBe("<m><b>2</b>")
    expect(render(bare.formatter, [])).toBe("")
  })
})

describe("itemTooltip", () => {
  it("renders one item through its line", () => {
    const tooltip = itemTooltip(
      (p) => `${p.name} ${formatValue(numberAt(p, 1), "MW")}`,
      chartTheme(false),
    )
    expect(tooltip.trigger).toBe("item")
    expect(tooltip).toMatchObject(tooltipCard(chartTheme(false)))
    expect(render(tooltip.formatter, point({ name: "gas", value: 7 }))).toBe("gas <b>7</b> MW")
    expect(render(tooltip.formatter, [point({ name: "gas", value: 7 })])).toBe("gas <b>7</b> MW")
  })
})

describe("changeLine", () => {
  it("signs the change, scales it and adds the percent", () => {
    expect(changeLine(1500, 3.456, "MW", "Base")).toBe("vs Base +<b>1.5</b> GW (+3.5%)")
    expect(changeLine(-20, -2, "MW", "Base")).toBe("vs Base −<b>20</b> MW (−2.0%)")
  })

  it("leaves the percent out when there is none and dashes a missing change", () => {
    expect(changeLine(5, null, "MW", "A<B")).toBe("vs A&lt;B +<b>5</b> MW")
    expect(changeLine(null, null, "MW", "Base")).toBe("vs Base <b>–</b>")
  })
})
