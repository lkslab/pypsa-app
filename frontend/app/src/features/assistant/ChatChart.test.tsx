/**
 * `ChatChart` in isolation: no card, a view-only `ChartPill` with Copy
 * directive standing in for the report's edit actions. The underlying
 * `PlotChart`/`FigureChart` rendering contracts (frame defaults, error
 * slots) are those components' own tests' job, this file only pins the
 * routing, the pill's action set and the copy behavior.
 */
import { render, screen, waitFor } from "@testing-library/react"
import { QueryClientProvider } from "@tanstack/react-query"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"
import type { CustomFigurePart, NetworkResponse, PlotPart, PlotRenderResponse } from "@/lib/api/client"
import { PlotDataProvider } from "@/features/reports"
import { stubClipboard, stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import { ChatChart } from "./ChatChart"

const setOption = vi.fn()
const init = vi.fn(() => ({ setOption, dispose: vi.fn(), resize: vi.fn() }))
vi.mock("echarts", () => ({ init }))
vi.mock("echarts/theme/dark", () => ({}))

let restoreClipboard: (() => void) | undefined

afterEach(() => {
  vi.clearAllMocks()
  restoreClipboard?.()
  restoreClipboard = undefined
})

const NETWORK_ID = "11111111-1111-1111-1111-111111111111"
const PROJECT_ID = "22222222-2222-2222-2222-222222222222"

const NETWORK: NetworkResponse = {
  id: NETWORK_ID,
  filename: "base.nc",
  name: "Base case",
  created_at: "2026-01-01T00:00:00Z",
  project_id: "p1",
  effective_role: "editor",
  record_missing: false,
}

const RENDER: PlotRenderResponse = {
  kind: "capacity",
  network_id: NETWORK_ID,
  chart: "bar",
  params: {},
  option: { series: [{ type: "bar", name: "Gas", data: [1] }] },
  frame: { columns: ["a"], rows: [[1]] },
  frame_defaults: { title: "capacity default title", subtitle: null, unit: "MW" },
}

const PLOT_PART: PlotPart = {
  type: "plot",
  kind: "capacity",
  network_id: NETWORK_ID,
  params: {},
  directive: "::plot{kind=capacity network=base}",
}

const FIGURE_PART: CustomFigurePart = {
  type: "custom-figure",
  figure_id: "fig1",
  project_id: PROJECT_ID,
  title: "Custom bundle",
  directive: "::figure{id=fig1 project=demo}",
}

function mount(part: PlotPart | CustomFigurePart, http: FetchStub) {
  http.route(`/api/v1/networks/${NETWORK_ID}`, NETWORK)
  http.route(`/api/v1/networks/${NETWORK_ID}/components/Carrier`, {
    columns: [],
    component: "Carrier",
    data: [],
    dtypes: {},
    index: [],
    limit: 500,
    offset: 0,
    total: 0,
  })
  const qc = testQueryClient()
  return render(
    <QueryClientProvider client={qc}>
      <PlotDataProvider>
        <ChatChart part={part} />
      </PlotDataProvider>
    </QueryClientProvider>,
  )
}

describe("ChatChart", () => {
  it("renders a plot part's frame title and canvas with no card", async () => {
    const http = stubFetch()
    http.route("/api/v1/plots/batch", { results: { "0": { ok: RENDER } } })

    const { container } = mount(PLOT_PART, http)

    expect(await screen.findByText("capacity default title")).toBeInTheDocument()
    await waitFor(() => expect(setOption).toHaveBeenCalled())
    expect(container.querySelector('[data-slot="card"]')).not.toBeInTheDocument()
  })

  it("exposes Download PNG, Fullscreen and Copy directive, no Delete", async () => {
    const http = stubFetch()
    http.route("/api/v1/plots/batch", { results: { "0": { ok: RENDER } } })

    mount(PLOT_PART, http)
    await screen.findByText("capacity default title")

    expect(screen.getByRole("button", { name: "Download PNG" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Fullscreen" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Copy directive" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Delete" })).not.toBeInTheDocument()
  })

  it("copies the part's directive to the clipboard and flips the label to Copied", async () => {
    const http = stubFetch()
    http.route("/api/v1/plots/batch", { results: { "0": { ok: RENDER } } })
    const user = userEvent.setup()

    mount(PLOT_PART, http)
    await screen.findByText("capacity default title")
    // Stubbed only now: `userEvent.setup()` installs its own clipboard stub on
    // first use, which would otherwise clobber this one.
    const { writeText, restore } = stubClipboard()
    restoreClipboard = restore
    await user.click(screen.getByRole("button", { name: "Copy directive" }))

    expect(writeText).toHaveBeenCalledWith("::plot{kind=capacity network=base}")
    expect(await screen.findByRole("button", { name: "Copied" })).toBeInTheDocument()
  })

  it("renders a custom-figure part through FigureChart", async () => {
    const http = stubFetch()
    http.route(`/api/v1/projects/${PROJECT_ID}/figures/fig1/figure.json`, {
      version: 1,
      option: { series: [{ type: "bar", name: "Gas", data: [1, 2] }] },
      datasets: {},
    })
    http.route(`/api/v1/projects/${PROJECT_ID}/figures/fig1/meta.json`, {
      title: "Meta title",
      networks: "custom",
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
    })

    mount(FIGURE_PART, http)

    expect(await screen.findByText("Meta title")).toBeInTheDocument()
    await waitFor(() => expect(setOption).toHaveBeenCalled())
  })
})
