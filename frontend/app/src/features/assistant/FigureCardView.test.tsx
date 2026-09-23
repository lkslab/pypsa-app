/**
 * The presentational figure card: binds an inline spec through EChart and
 * hands every render failure to its caller. echarts is mocked the way
 * EChart.test.tsx does it, since jsdom cannot render a real chart; the probe
 * test gates `dispatchAction` on `setOptionCalls` because real ECharts no-ops
 * it until `setOption` has applied.
 */
import { render, screen, waitFor } from "@testing-library/react"
import { afterEach, describe, expect, it, vi } from "vitest"
import type { FigureSpec } from "@/components/chart"
import { FigureCardView } from "./FigureCardView"

const dispose = vi.fn()
const resize = vi.fn()
const getDataURL = vi.fn(() => "data:image/png;base64,xxx")
const dispatchAction = vi.fn()
let setOptionCalls = 0
const setOption = vi.fn(() => {
  setOptionCalls += 1
})
const init = vi.fn(() => ({ setOption, dispose, resize, dispatchAction, getDataURL }))

vi.mock("echarts", () => ({ init }))
vi.mock("echarts/theme/dark", () => ({}))

afterEach(() => {
  vi.clearAllMocks()
  setOptionCalls = 0
})

const SPEC: FigureSpec = {
  version: 1,
  option: {
    dataset: [{ id: "ldc" }],
    xAxis: { type: "value" },
    yAxis: { type: "value" },
    series: [{ type: "line", name: "onwind", datasetId: "ldc", encode: { x: "hour", y: "load" } }],
  },
  datasets: { ldc: { columns: ["hour", "load"], rows: [[1, 98.2], [2, 97.9]] } },
}

const BAD_SPEC: FigureSpec = {
  version: 1,
  option: { dataset: [{ id: "missing" }], series: [] },
  datasets: {},
}

const plain = { colorFor: () => undefined, nameFor: (n: string) => n }

describe("FigureCardView", () => {
  it("renders the name and caption and binds the spec into a chart", async () => {
    render(<FigureCardView name="fig-result" caption="two scenarios" spec={SPEC} figureStyle={plain} />)

    expect(screen.getByText("fig-result")).toBeInTheDocument()
    expect(screen.getByText("two scenarios")).toBeInTheDocument()
    await waitFor(() => expect(setOption).toHaveBeenCalled())
  })

  it("shows the could-not-load slot and reports a bind error", async () => {
    const onRenderFailure = vi.fn()
    render(<FigureCardView name="fig-result" spec={BAD_SPEC} figureStyle={plain} onRenderFailure={onRenderFailure} />)

    expect(screen.getByText("Could not load this figure.")).toBeInTheDocument()
    await waitFor(() => expect(onRenderFailure).toHaveBeenCalledWith('figure references unknown dataset "missing"'))
    expect(init).not.toHaveBeenCalled()
  })

  it("flags a tooltip probe failure once the option applied and reports it", async () => {
    dispatchAction.mockImplementation(() => {
      if (setOptionCalls < 1) return
      throw new Error("showTip crashed")
    })
    const onRenderFailure = vi.fn()
    render(<FigureCardView name="fig-result" spec={SPEC} figureStyle={plain} onRenderFailure={onRenderFailure} />)

    await waitFor(() => expect(screen.getByText("Tooltip broken")).toBeInTheDocument())
    expect(onRenderFailure).toHaveBeenCalledWith("showTip crashed")
  })

  it("shows a render failure when setOption itself throws and reports it", async () => {
    setOption.mockImplementationOnce(() => {
      throw new Error("Sankey is a DAG, the original data has cycle!")
    })
    const onRenderFailure = vi.fn()
    render(<FigureCardView name="fig-energy-flows" spec={SPEC} figureStyle={plain} onRenderFailure={onRenderFailure} />)

    await waitFor(() => expect(screen.getByText("Could not render this figure.")).toBeInTheDocument())
    expect(onRenderFailure).toHaveBeenCalledWith("Sankey is a DAG, the original data has cycle!")
    expect(dispatchAction).not.toHaveBeenCalled()
  })

  it("colours a series by name through colorFor", async () => {
    render(<FigureCardView name="fig-result" spec={SPEC} figureStyle={{ colorFor: (n) => (n === "onwind" ? "#123456" : undefined), nameFor: (n) => n }} />)

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    const option = (setOption.mock.calls[0] as unknown[])[0] as { series: { itemStyle?: { color?: string } }[] }
    expect(option.series[0].itemStyle?.color).toBe("#123456")
  })
})
