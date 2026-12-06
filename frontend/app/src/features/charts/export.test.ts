import { afterEach, describe, expect, it, vi } from "vitest"
import type { ECharts } from "echarts"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { useThemeStore } from "@/lib/theme"
import { downloadCsv, downloadEChartPng } from "./export"

function fakeChart(): ECharts {
  return { getDataURL: vi.fn(() => "data:image/png;base64,xxx") } as unknown as ECharts
}

const createObjectURL = vi.fn((_blob: Blob) => "blob:chart")
const revokeObjectURL = vi.fn()

afterEach(() => {
  useThemeStore.setState({ isDark: false })
  vi.restoreAllMocks()
  createObjectURL.mockClear()
  revokeObjectURL.mockClear()
})

describe("downloadEChartPng", () => {
  it("exports on a white background in light mode", () => {
    const chart = fakeChart()
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {})

    downloadEChartPng(chart, "Load duration curve")

    expect(chart.getDataURL).toHaveBeenCalledWith({ pixelRatio: 2, backgroundColor: "#ffffff" })
  })

  it("exports on the surface token when the app is in dark mode", () => {
    useThemeStore.setState({ isDark: true })
    const chart = fakeChart()
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {})

    downloadEChartPng(chart, "Load duration curve")

    expect(chart.getDataURL).toHaveBeenCalledWith({
      pixelRatio: 2,
      backgroundColor: chartTheme(true).surface,
    })
  })
})

describe("downloadCsv", () => {
  it("writes RFC 4180 rows: commas, quotes and newlines quoted, CRLF line ends", async () => {
    // jsdom's URL has no object-URL methods; the file-scoped globals take the recording pair.
    URL.createObjectURL = createObjectURL
    URL.revokeObjectURL = revokeObjectURL
    const downloads: string[] = []
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      downloads.push(this.download)
    })

    downloadCsv(
      {
        columns: ["a,b", "c"],
        rows: [
          ['say "hi"', null],
          ["x\ny", 2],
        ],
      },
      "My chart!",
    )

    expect(createObjectURL).toHaveBeenCalledTimes(1)
    const blob = createObjectURL.mock.calls[0][0]
    expect(blob.type).toBe("text/csv;charset=utf-8")
    expect(await blob.text()).toBe('"a,b",c\r\n"say ""hi""",\r\n"x\ny",2\r\n')
    expect(downloads).toEqual(["my-chart.csv"])
    expect(revokeObjectURL).toHaveBeenCalledWith("blob:chart")
  })

  it("prefixes formula-leading text with an apostrophe and leaves numbers alone", async () => {
    URL.createObjectURL = createObjectURL
    URL.revokeObjectURL = revokeObjectURL
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {})

    downloadCsv(
      {
        columns: ['=HYPERLINK("x")', "+1+1", "label"],
        rows: [
          ["@SUM(A1)", -3, "-cmd"],
          ["\tx", '=A1,"x"', "plain"],
        ],
      },
      "t",
    )

    const blob = createObjectURL.mock.calls[0][0]
    expect(await blob.text()).toBe(
      '"\'=HYPERLINK(""x"")",\'+1+1,label\r\n' +
        "'@SUM(A1),-3,'-cmd\r\n" +
        '\'\tx,"\'=A1,""x""",plain\r\n',
    )
  })
})
