import { describe, expect, it } from "vitest"
import type {
  DefaultLabelFormatterCallbackParams,
  TooltipComponentFormatterCallbackParams,
} from "echarts"
import { axisTooltip, formatValue, itemTooltip, numberAt } from "./tooltip"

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
    expect(formatValue(12.345, "GW")).toBe("<b>12.345</b> GW")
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
  const names: Record<string, string> = { onwind: "Onshore Wind", solar: "Solar" }
  const tooltip = axisTooltip({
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
    const lines = html.split("<br/>")
    expect(lines[0]).toBe("Solar")
    expect(lines[1]).toBe("<m>Onshore Wind <b>12.345</b> GW")
    expect(lines[2]).toBe("&lt;b&gt; <b>1e-13</b> GW")
    expect(html).not.toContain("onwind")
  })

  it("drops the series label when the series has no name to show", () => {
    const bare = axisTooltip({
      pointer: "cross",
      header: () => "h",
      series: () => "",
      unit: null,
      valueIndex: 1,
    })
    expect(render(bare.formatter, [point({ value: 2 })])).toBe("h<br/><m><b>2</b>")
    expect(render(bare.formatter, point({ value: 2 }))).toBe("<m><b>2</b>")
    expect(render(bare.formatter, [])).toBe("")
  })
})

describe("itemTooltip", () => {
  it("renders one item through its line", () => {
    const tooltip = itemTooltip((p) => `${p.name} ${formatValue(numberAt(p, 1), "MW")}`)
    expect(tooltip.trigger).toBe("item")
    expect(render(tooltip.formatter, point({ name: "gas", value: 7 }))).toBe("gas <b>7</b> MW")
    expect(render(tooltip.formatter, [point({ name: "gas", value: 7 })])).toBe("gas <b>7</b> MW")
  })
})
