import { afterEach, describe, expect, it, vi } from "vitest"
import type { ECharts } from "echarts"
import { downloadEChartPng, toCsv } from "./export"

function fakeChart(): ECharts {
  return { getDataURL: vi.fn(() => "data:image/png;base64,xxx") } as unknown as ECharts
}

afterEach(() => {
  document.documentElement.classList.remove("dark")
  vi.restoreAllMocks()
})

describe("downloadEChartPng", () => {
  it("exports on a white background in light mode", () => {
    const chart = fakeChart()
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {})

    downloadEChartPng(chart, "Load duration curve")

    expect(chart.getDataURL).toHaveBeenCalledWith({ pixelRatio: 2, backgroundColor: "#ffffff" })
  })

  it("exports on a dark background when the app is in dark mode", () => {
    document.documentElement.classList.add("dark")
    const chart = fakeChart()
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {})

    downloadEChartPng(chart, "Load duration curve")

    expect(chart.getDataURL).toHaveBeenCalledWith({ pixelRatio: 2, backgroundColor: "#191919" })
  })
})

describe("toCsv", () => {
  it("quotes commas, quotes and newlines and ends lines with CRLF", () => {
    expect(toCsv({ columns: ["a,b", "c"], rows: [['say "hi"', null], ["x\ny", 2]] })).toBe(
      '"a,b",c\r\n"say ""hi""",\r\n"x\ny",2\r\n',
    )
  })
})
