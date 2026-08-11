/**
 * The fence projection. Round-tripping one block is the contract: what a reader
 * edits as text has to come back as the same block, and text that is off has to
 * come back as nothing at all rather than as a half-built one.
 */
import { describe, expect, it } from "vitest"
import type { ChartBlock, KpiBlock } from "./blocks"
import { parseFence, serializeFence } from "./source"

const chart = (partial: Partial<ChartBlock> = {}): ChartBlock => ({
  type: "chart",
  id: "b1",
  title: "",
  statistic: "capex",
  viz: "bar",
  width: 0.5,
  parameters: {},
  ...partial,
})

const kpi = (partial: Partial<KpiBlock> = {}): KpiBlock => ({
  type: "kpi",
  id: "k1",
  title: "System Cost",
  statistic: "system_cost",
  agg: "sum",
  unit: "EUR",
  width: 0.33,
  parameters: {},
  ...partial,
})

const fence = (...lines: string[]) => lines.join("\n")

describe("serialize", () => {
  it("writes every chart field", () => {
    expect(
      serializeFence(
        chart({
          statistic: "energy_balance",
          viz: "area",
          width: 0.5,
          title: "Energy balance",
          parameters: { groupby: ["carrier"], aggregate_time: false },
        }),
      ),
    ).toBe(
      fence(
        "```chart",
        "statistic: energy_balance",
        "viz: area",
        "title: Energy balance",
        "width: 0.5",
        'parameters: {"groupby":["carrier"],"aggregate_time":false}',
        "```",
      ),
    )
  })

  it("leaves out an empty title and empty parameters", () => {
    expect(serializeFence(chart())).toBe(
      fence("```chart", "statistic: capex", "viz: bar", "width: 0.5", "```"),
    )
  })

  it("leaves out a full width, which is the default", () => {
    expect(serializeFence(chart({ width: 1 }))).toBe(fence("```chart", "statistic: capex", "viz: bar", "```"))
  })

  it("writes every kpi field", () => {
    expect(
      serializeFence(kpi({ statistic: "prices", title: "Average price", unit: "EUR/MWh", agg: "mean" })),
    ).toBe(
      fence(
        "```kpi",
        "statistic: prices",
        "agg: mean",
        "title: Average price",
        "unit: EUR/MWh",
        "width: 0.33",
        "```",
      ),
    )
  })

  it("leaves out a kpi title that is just the statistic's label", () => {
    expect(serializeFence(kpi({ title: "System Cost", unit: "" }))).toBe(
      fence("```kpi", "statistic: system_cost", "agg: sum", "width: 0.33", "```"),
    )
  })
})

describe("parse", () => {
  it("reads every chart field", () => {
    expect(
      parseFence(
        fence(
          "```chart",
          "statistic: energy_balance",
          "viz: line",
          "width: 0.5",
          "title: Energy balance",
          'parameters: {"groupby": ["carrier"]}',
          "```",
        ),
      ),
    ).toEqual({
      type: "chart",
      id: "",
      statistic: "energy_balance",
      viz: "line",
      width: 0.5,
      title: "Energy balance",
      parameters: { groupby: ["carrier"] },
    })
  })

  it("defaults the fields a chart leaves out", () => {
    expect(parseFence("```chart\nstatistic: capex\n```")).toEqual(
      expect.objectContaining({ viz: "bar", width: 1, title: "", parameters: {} }),
    )
  })

  it("reads every kpi field", () => {
    expect(parseFence("```kpi\nstatistic: prices\ntitle: Prices\nunit: EUR/MWh\nagg: mean\n```")).toEqual({
      type: "kpi",
      id: "",
      statistic: "prices",
      title: "Prices",
      unit: "EUR/MWh",
      agg: "mean",
      width: 1,
      parameters: {},
    })
  })

  it("defaults a kpi title to the statistic's label", () => {
    expect(parseFence("```kpi\nstatistic: system_cost\n```")).toEqual(
      expect.objectContaining({ title: "System Cost", agg: "sum", unit: "" }),
    )
  })

  it("ignores the blank space around the fence", () => {
    expect(parseFence("\n  ```chart\nstatistic: capex\n```  \n")).toEqual(
      expect.objectContaining({ type: "chart", statistic: "capex" }),
    )
  })
})

describe("round trip", () => {
  it("comes back as the same chart, for the caller to re-id", () => {
    const before = chart({
      title: "Supply",
      statistic: "supply",
      viz: "area",
      width: 1,
      parameters: { groupby: ["carrier"], nice_names: true },
    })
    expect(parseFence(serializeFence(before))).toEqual({ ...before, id: "" })
  })

  it("comes back as the same kpi", () => {
    const before = kpi({ statistic: "opex", title: "Opex", unit: "", agg: "max" })
    expect(parseFence(serializeFence(before))).toEqual({ ...before, id: "" })
  })
})

describe("text that does not describe a block is null", () => {
  const cases: Array<[string, string]> = [
    ["an unknown statistic", "```chart\nstatistic: nonsense\n```"],
    ["an unknown key", "```chart\nstatistic: capex\nwidht: 0.5\n```"],
    ["a repeated key", "```chart\nstatistic: capex\nstatistic: opex\n```"],
    ["an unknown viz", "```chart\nstatistic: capex\nviz: pie\n```"],
    ["a width that is not a number", "```chart\nstatistic: capex\nwidth: wide\n```"],
    ["a width past the whole column", "```chart\nstatistic: capex\nwidth: 2\n```"],
    ["a width of nothing at all", "```chart\nstatistic: capex\nwidth: 0\n```"],
    ["an unknown agg", "```kpi\nstatistic: capex\nagg: median\n```"],
    ["a chart key in a kpi", "```kpi\nstatistic: capex\nviz: bar\n```"],
    ["broken parameters json", "```chart\nstatistic: capex\nparameters: {groupby\n```"],
    ["parameters that are not an object", "```chart\nstatistic: capex\nparameters: [1]\n```"],
    ["a missing statistic", "```kpi\ntitle: Nameless\n```"],
    ["a missing closing fence", "```chart\nstatistic: capex"],
    ["a first line that is not a fence", "Just prose.\n```chart\nstatistic: capex\n```"],
    ["another language's fence", "```python\nstatistic: capex\n```"],
    ["nothing at all", ""],
  ]

  for (const [name, text] of cases) {
    it(`for ${name}`, () => expect(parseFence(text)).toBeNull())
  }
})
