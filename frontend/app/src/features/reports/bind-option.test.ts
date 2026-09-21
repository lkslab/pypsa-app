import { describe, expect, it } from "vitest"
import { bindPlotOption } from "./bind-option"

describe("bindPlotOption", () => {
  it("strips a title key", () => {
    const bound = bindPlotOption({ title: { text: "Ignored" }, series: [] }, () => "#fff")
    expect(bound).not.toHaveProperty("title")
  })

  it("colours a series by name when it carries no colour of its own", () => {
    const bound = bindPlotOption(
      { series: [{ type: "bar", name: "Gas" }] },
      (name) => (name === "Gas" ? "#00ff00" : "#000000"),
    )
    expect((bound.series as { itemStyle: { color: string } }[])[0].itemStyle.color).toBe("#00ff00")
  })

  it("leaves a series with its own colour untouched", () => {
    const colorFor = () => "#00ff00"
    const bound = bindPlotOption(
      { series: [{ type: "bar", name: "Gas", itemStyle: { color: "#123456" } }] },
      colorFor,
    )
    expect((bound.series as { itemStyle: { color: string } }[])[0].itemStyle.color).toBe("#123456")
  })

  it("does not mutate the input option", () => {
    const input = { title: { text: "x" }, series: [{ type: "bar", name: "Gas" }] }
    bindPlotOption(input, () => "#00ff00")
    expect(input).toHaveProperty("title")
    expect((input.series[0] as { itemStyle?: unknown }).itemStyle).toBeUndefined()
  })
})
