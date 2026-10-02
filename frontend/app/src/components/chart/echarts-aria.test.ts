// Pins the real ECharts aria behavior the mocked seam in EChart.test.tsx cannot see.
import * as echarts from "echarts"
import { afterEach, describe, expect, it } from "vitest"

let chart: echarts.ECharts | null = null

afterEach(() => {
  chart?.dispose()
  chart = null
})

describe("echarts aria", () => {
  it("sets role=img and a generated aria-label on the container", () => {
    const el = document.createElement("div")
    chart = echarts.init(el, undefined, { renderer: "svg", width: 400, height: 300 })

    chart.setOption({
      aria: { enabled: true },
      xAxis: { type: "category", data: ["a", "b"] },
      yAxis: {},
      series: [{ type: "line", data: [1, 2] }],
    })

    expect(el.getAttribute("role")).toBe("img")
    expect(el.getAttribute("aria-label")).toBeTruthy()
  })
})
