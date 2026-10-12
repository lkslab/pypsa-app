/**
 * `PlotChart` in isolation, a plain render (no Tiptap editor around it), the
 * frame plus canvas `PlotNodeView` wraps. `PlotNodeView.test.tsx` covers the
 * same rendering behaviour mounted through a real node view. This file pins
 * the component's own props contract, the one Task 10's chat plot part also
 * mounts against. echarts is mocked the same way `EChart.test.tsx` does it,
 * since jsdom cannot render a real chart.
 */
import { render, screen, waitFor } from "@testing-library/react"
import { QueryClientProvider } from "@tanstack/react-query"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { NetworkDetail, PlotRender } from "@/lib/api/client"
import { useTabStore } from "@/stores/tabs"
import { NETWORK_ENTRY, stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import { PlotChart } from "./PlotChart"
import { PlotDataProvider } from "./plot-data"

const setOption = vi.fn()
const init = vi.fn(() => ({ setOption, dispose: vi.fn(), resize: vi.fn() }))
vi.mock("echarts", () => ({ init }))
vi.mock("echarts/theme/dark", () => ({}))

let http: FetchStub

const NETWORK_PATH = "results/networks/base.record"

const NETWORK: NetworkDetail = {
  ...NETWORK_ENTRY,
  path: NETWORK_PATH,
  name: "Base case",
  effective_role: "editor",
}

const EMPTY_CARRIER_TABLE = {
  columns: [],
  component: "Carrier",
  data: [],
  dtypes: {},
  index: [],
  limit: 500,
  offset: 0,
  total: 0,
}

const RENDER: PlotRender = {
  kind: "capacity",
  network: NETWORK_PATH,
  chart: "bar",
  params: {},
  option: { title: { text: "dropped" }, series: [{ type: "bar", name: "Gas", data: [1] }] },
  frame: { columns: ["a"], rows: [[1]] },
  frame_defaults: { title: "capacity default title", subtitle: null, unit: "MW" },
}

beforeEach(() => {
  http = stubFetch()
  useTabStore.setState({ activeProjectId: "p1" })
  http.route("/api/v1/projects/p1/networks", { data: [{ ...NETWORK_ENTRY, path: NETWORK_PATH, name: "Base case" }] })
  http.route("/api/v1/projects/p1/networks/detail", NETWORK)
  http.route("/api/v1/projects/p1/networks/components/Carrier", EMPTY_CARRIER_TABLE)
  http.route("/api/v1/plots/batch", { results: { "0": { ok: RENDER } } })
})

afterEach(() => {
  vi.clearAllMocks()
  useTabStore.setState({ projects: {}, activeProjectId: null })
})

function mount(overrides: Partial<Parameters<typeof PlotChart>[0]> = {}) {
  const qc = testQueryClient()
  return render(
    <QueryClientProvider client={qc}>
      <PlotDataProvider>
        <PlotChart
          kind="capacity"
          network={NETWORK_PATH}
          params={{}}
          frame={{}}
          width="full"
          stacked={false}
          selected={false}
          editable={false}
          {...overrides}
        />
      </PlotDataProvider>
    </QueryClientProvider>,
  )
}

describe("PlotChart", () => {
  it("renders a batch response inside ChartFrame, title dropped, series coloured", async () => {
    mount()

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    const [option] = setOption.mock.calls.at(-1) as [Record<string, unknown>]
    expect(option).not.toHaveProperty("title")
    const series = option.series as { itemStyle: { color: string } }[]
    expect(series[0].itemStyle.color).toEqual(expect.any(String))

    // ChartFrame's own title field, backed by the plot registry's frame_defaults.
    expect(await screen.findByText("capacity default title")).toBeInTheDocument()
  })

  it("defaults the source line to the network name, without the unit", async () => {
    mount()

    expect(await screen.findByText("Source: Base case")).toBeInTheDocument()
  })

  it("shows the loading skeleton before the batch resolves", () => {
    const { container } = mount()
    expect(container.querySelector(".animate-pulse")).toBeInTheDocument()
  })

  it("shows a batch item's error in the frame slot instead of a chart", async () => {
    http.route("/api/v1/plots/batch", { results: { "0": { error: { status: 422, detail: "unknown carrier" } } } })

    mount()

    expect(await screen.findByText("unknown carrier")).toBeInTheDocument()
    expect(init).not.toHaveBeenCalled()
  })

  it("reports the chart, option and data through onChart once rendered", async () => {
    const onChart = vi.fn()
    mount({ onChart })

    await waitFor(() => {
      const call = onChart.mock.calls.at(-1)
      expect(call?.[2]).toMatchObject({ kind: "capacity" })
    })
  })

  it("shows a Choose a network placeholder and issues no render request when network is empty", async () => {
    mount({ network: "" })

    expect(await screen.findByText("Choose a network")).toBeInTheDocument()
    expect(init).not.toHaveBeenCalled()
    await waitFor(() => expect(http.requests.some((r) => r.path === "/api/v1/plots/batch")).toBe(false))
  })

  it("shows the loading skeleton with aspect classes instead of a px height when sizing is aspect", () => {
    const { container } = mount({ sizing: "aspect" })

    const skeleton = container.querySelector(".animate-pulse")
    expect(skeleton).toHaveClass("aspect-4/3", "min-h-60")
    expect(skeleton).not.toHaveAttribute("style")
  })

  it("shows the error placeholder with aspect classes instead of a px height when sizing is aspect", async () => {
    http.route("/api/v1/plots/batch", { results: { "0": { error: { status: 422, detail: "unknown carrier" } } } })

    mount({ sizing: "aspect" })

    const placeholder = await screen.findByText("unknown carrier")
    expect(placeholder).toHaveClass("aspect-4/3", "min-h-60")
    expect(placeholder).not.toHaveAttribute("style")
  })
})
