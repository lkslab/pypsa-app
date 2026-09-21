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

  it("colours an unnamed bar series over a category x-axis per datum", () => {
    const colorFor = (name: string) => ({ gas: "#111111", wind: "#222222" })[name] ?? "#000000"
    const bound = bindPlotOption(
      {
        series: [{ type: "bar", data: [5, 8] }],
        xAxis: { type: "category", data: ["gas", "wind"] },
      },
      colorFor,
    )
    const data = (bound.series as { data: { value: number; itemStyle: { color: string } }[] }[])[0].data
    expect(data).toEqual([
      { value: 5, itemStyle: { color: "#111111" } },
      { value: 8, itemStyle: { color: "#222222" } },
    ])
  })

  it("colours an unnamed horizontal bar series over a category y-axis", () => {
    const colorFor = (name: string) => ({ gas: "#111111", wind: "#222222" })[name] ?? "#000000"
    const bound = bindPlotOption(
      {
        series: [{ type: "bar", data: [5, 8] }],
        yAxis: { type: "category", data: ["gas", "wind"] },
      },
      colorFor,
    )
    const data = (bound.series as { data: { value: number; itemStyle: { color: string } }[] }[])[0].data
    expect(data).toEqual([
      { value: 5, itemStyle: { color: "#111111" } },
      { value: 8, itemStyle: { color: "#222222" } },
    ])
  })

  it("leaves a named series over a category axis to colorSeriesByName instead", () => {
    const bound = bindPlotOption(
      {
        series: [
          { type: "bar", name: "Gas", data: [5, 8] },
          { type: "bar", name: "Wind", data: [3, 4] },
        ],
        xAxis: { type: "category", data: ["2030", "2040"] },
      },
      (name) => (name === "Gas" ? "#111111" : "#222222"),
    )
    const series = bound.series as { name: string; data: unknown[]; itemStyle: { color: string } }[]
    expect(series[0].itemStyle.color).toBe("#111111")
    expect(series[0].data).toEqual([5, 8])
    expect(series[1].itemStyle.color).toBe("#222222")
  })

  it("leaves a non-bar series over a category axis untouched", () => {
    const bound = bindPlotOption(
      {
        series: [{ type: "line", data: [5, 8] }],
        xAxis: { type: "category", data: ["gas", "wind"] },
      },
      () => "#111111",
    )
    expect((bound.series as { data: unknown[] }[])[0].data).toEqual([5, 8])
  })

  it("leaves an object-shaped datum with its own itemStyle.color alone", () => {
    const bound = bindPlotOption(
      {
        series: [{ type: "bar", data: [{ value: 5, itemStyle: { color: "#abcdef" } }, 8] }],
        xAxis: { type: "category", data: ["gas", "wind"] },
      },
      () => "#111111",
    )
    const data = (bound.series as { data: unknown[] }[])[0].data
    expect(data[0]).toEqual({ value: 5, itemStyle: { color: "#abcdef" } })
    expect(data[1]).toEqual({ value: 8, itemStyle: { color: "#111111" } })
  })

  it("leaves an unnamed bar series with no category axis untouched", () => {
    const bound = bindPlotOption({ series: [{ type: "bar", data: [5, 8] }] }, () => "#111111")
    expect((bound.series as { data: unknown[] }[])[0].data).toEqual([5, 8])
  })

  it("sets a tighter default grid when the option carries none", () => {
    const bound = bindPlotOption({ series: [] }, () => "#000000")
    expect(bound.grid).toEqual({ top: 28, right: 16, bottom: 28, left: 40, containLabel: true })
  })

  it("leaves an option's own grid untouched", () => {
    const grid = { top: 4 }
    const bound = bindPlotOption({ series: [], grid }, () => "#000000")
    expect(bound.grid).toEqual(grid)
  })
})
